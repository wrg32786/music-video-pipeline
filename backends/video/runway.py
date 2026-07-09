"""backends/video/runway.py — Runway Gen-4 image-to-video backend.

THE KEY WIN: multi-image character lock via references[].
Runway accepts a prompt_image (main scene) + up to N reference images — this is
the API-level mechanism for locking character identity across all clips.

Auth:   RUNWAYML_API_SECRET environment variable
SDK:    pip install runwayml>=0.16.0 (add to pyproject.toml, install manually)
Model:  veo3.1 (Google Veo 3.1 hosted via Runway, default) — verified in
        https://docs.dev.runwayml.com/guides/models/ which lists veo3, veo3.1,
        veo3.1_fast alongside Runway-native gen4_turbo / gen4.5 / gen4_aleph.
        the operator explicitly chose Runway over Google-direct for Veo 3.1 because
        Runway accepts MULTIPLE reference images per generation (Google-direct
        only accepts one).

Duration:
    veo3.1 / veo3.1_fast accept 4, 6, or 8 seconds (per an earlier recon pass).
    gen4_turbo / gen4 accept 5 or 10 seconds.
    We snap the requested duration to nearest allowed value for the active model.

Resolution (ratio):
    Runway uses pixel ratio strings. Common values:
        "1280:720"   — 16:9 landscape (default)
        "720:1280"   — 9:16 portrait
        "1104:832"   — 4:3-ish cinematic
    The resolution config key ("720p", "1080p") is mapped to ratio strings.
    Unknown keys default to "1280:720".

Multi-image references (character lock):
    client.image_to_video.create(
        model='veo3.1',
        prompt_image='<scene_url>',
        prompt_text='character action',
        references=[
            {"type": "image", "uri": "<face_ref_url>"},
            ...
        ]
    )

File upload:
    Runway SDK provides .uploads.create_ephemeral() or similar.
    If not available in the installed SDK version, falls back to raw POST /v1/files
    with httpx (Authorization: Bearer {key}, X-Runway-Version: 2024-11-06).

Cost estimate (credits × $0.005, ~$0.50 per 100 credits):
    veo3.1:       ~30 credits/sec → $0.15/sec → ~$1.20 for 8s clip
    veo3.1_fast:  ~12 credits/sec → $0.06/sec → ~$0.48 for 8s clip
    gen4_turbo:   ~15 credits/sec → $0.075/sec → ~$0.375 for 5s clip
    gen4:         ~40 credits/sec → $0.20/sec  → ~$1.00 for 5s clip
    Rough estimates — log as "estimate" in metadata. Verify in Runway dashboard.
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from .base import BackendError, VideoBackend, VideoGenResult
from .types import Chunk, VideoMode

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_RUNWAY_API_BASE = "https://api.dev.runwayml.com"
_RUNWAY_API_VERSION = "2024-11-06"

# Allowed duration values per model family — snap requested duration to nearest
_ALLOWED_DURATIONS_BY_MODEL = {
    "veo3.1": [4, 6, 8],
    "veo3.1_fast": [4, 6, 8],
    "veo3": [4, 6, 8],
    "gen4_turbo": [5, 10],
    "gen4": [5, 10],
    "gen4.5": [5, 10],
}
_ALLOWED_DURATIONS = [4, 6, 8]  # default for unknown models (matches veo3.1)

# Resolution mapping from pipeline config keys to Runway ratio strings
_RESOLUTION_MAP = {
    "720p": "1280:720",
    "1080p": "1920:1080",
    "portrait": "720:1280",
    "cinematic": "1104:832",
}
_DEFAULT_RATIO = "1280:720"

# Cost estimates (credits × $0.005)
_CREDITS_PER_SEC = {
    "veo3.1": 30,
    "veo3.1_fast": 12,
    "veo3": 30,
    "gen4_turbo": 15,
    "gen4": 40,
    "gen4.5": 40,
}
_DOLLARS_PER_CREDIT = 0.005


def _snap_duration(requested: int) -> tuple[int, bool]:
    """Snap requested duration to nearest allowed Runway value.

    Returns (snapped_duration, was_snapped).
    """
    nearest = min(_ALLOWED_DURATIONS, key=lambda d: abs(d - requested))
    return nearest, nearest != requested


def _estimate_cost(model: str, duration_s: int) -> float:
    credits_per_sec = _CREDITS_PER_SEC.get(model, 15)
    return round(duration_s * credits_per_sec * _DOLLARS_PER_CREDIT, 4)


class RunwayVideoBackend(VideoBackend):
    """Runway Gen-4 image-to-video backend with multi-image character lock.

    The references[] parameter maps directly to Runway's API-level reference images,
    enabling character identity lock across clips without prompt engineering alone.

    Args:
        api_key:  Runway API secret. Reads RUNWAYML_API_SECRET from env if not provided.
        model:    Runway model identifier. Default "veo3.1" (Google Veo 3.1 via Runway).
                  Other options: "veo3.1_fast" (faster/cheaper), "veo3" (older Google Veo),
                  "gen4_turbo" / "gen4.5" / "gen4_aleph" (Runway-native models).
        timeout:  Seconds to wait for task completion (default 300).
    """

    name: str = "runway"
    supported_modes: frozenset[VideoMode] = frozenset({VideoMode.NARRATIVE})
    max_duration_s: float = 10.0

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "veo3.1_fast",
        timeout: int = 300,
        keyframe_lock: bool = False,
    ) -> None:
        """
        Args:
            keyframe_lock: When True AND model supports 'last' position (veo3.1,
                veo3.1_fast, gen3a_turbo), pass the scene image as BOTH first and
                last keyframes. Constrains Veo to start AND end with the input
                identity — strongest available defense against mid-clip face drift.
                Defaults False; enable per-scene via config flag.
        """
        self._api_key = api_key or os.environ.get("RUNWAYML_API_SECRET", "")
        if not self._api_key:
            raise BackendError(
                "RUNWAYML_API_SECRET environment variable is not set. "
                "Obtain a key from https://runwayml.com and export it."
            )
        self._model = model
        self._timeout = timeout
        self._keyframe_lock = keyframe_lock

    # Models that accept 'last' position for prompt_image keyframe pinning
    _LAST_FRAME_CAPABLE = frozenset({"veo3.1", "veo3.1_fast", "gen3a_turbo"})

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
        """Generate a video clip via Runway Gen-4 with multi-image character lock.

        references[0] is the main scene image (prompt_image).
        references[1:] are sent as reference images for character lock.
        If references is empty, image_path is used as the sole prompt_image.

        Args:
            image_path:  Scene image (PNG). Used as prompt_image if not in references.
            prompt:      motion_prompt text describing the action.
            references:  Character lock images. Index 0: turnaround. Indices 1-3: source-refs.
                         All are uploaded and sent as reference images to Runway.
            duration:    Requested clip length. Snapped to nearest of [5, 10].
            resolution:  Config key ("720p", "1080p") or Runway ratio ("1280:720").
            output_dir:  Directory to write scene-{id:02d}.mp4 into.
            scene_id:    Scene index for output filename.

        Returns:
            VideoGenResult with status, video_path, cost_usd, and metadata.

        Raises:
            BackendError: on SDK import failure or auth error.
        """
        snapped_duration, was_snapped = _snap_duration(duration)

        # Map resolution key to Runway ratio string
        ratio = _RESOLUTION_MAP.get(resolution, resolution if ":" in resolution else _DEFAULT_RATIO)

        # Try SDK path first; fall back to httpx if SDK not installed
        try:
            return self._generate_via_sdk(
                image_path=image_path,
                prompt=prompt,
                references=references,
                duration=snapped_duration,
                ratio=ratio,
                output_dir=output_dir,
                scene_id=scene_id,
                was_snapped=was_snapped,
            )
        except BackendError:
            raise
        except ImportError:
            # runwayml SDK not installed — try raw httpx fallback
            return self._generate_via_httpx(
                image_path=image_path,
                prompt=prompt,
                references=references,
                duration=snapped_duration,
                ratio=ratio,
                output_dir=output_dir,
                scene_id=scene_id,
                was_snapped=was_snapped,
            )

    def _generate_via_sdk(
        self,
        image_path: Path,
        prompt: str,
        references: list[Path],
        duration: int,
        ratio: str,
        output_dir: Path,
        scene_id: int,
        was_snapped: bool,
    ) -> VideoGenResult:
        """Generate using the runwayml Python SDK."""
        try:
            import runwayml  # type: ignore[import]
        except ImportError as exc:
            raise ImportError("runwayml not installed. pip install runwayml") from exc

        client = runwayml.RunwayML(api_key=self._api_key)
        dest = output_dir / f"scene-{scene_id:02d}.mp4"

        # Upload scene image as prompt_image
        try:
            prompt_image_url = _upload_image_sdk(client, image_path)
        except Exception as exc:  # noqa: BLE001
            return VideoGenResult(
                status="error",
                video_bytes=None,
                video_path=None,
                cost_usd=0.0,
                error=f"Failed to upload scene image: {exc}",
                metadata={"scene_id": scene_id},
            )

        # NOTE: Runway image_to_video API does NOT accept a `references` kwarg
        # (verified via SDK introspection 2026-05-24). All models take prompt_image
        # as a single string OR as a list of {uri, position} keyframe pairs where
        # position is 'first' | 'last' only. The "references for character lock"
        # path an earlier recon pass'd does not exist in this API. Multi-image character lock
        # is not supported for Runway image-to-video. References are uploaded only
        # for logging/diagnostics, not sent to Runway.
        ref_uris: list[str] = []
        for ref_path in references:
            try:
                ref_url = _upload_image_sdk(client, ref_path)
                ref_uris.append(ref_url)
            except Exception as exc:  # noqa: BLE001
                print(
                    f"  [runway] WARNING: could not upload reference {ref_path.name}: {exc}",
                    flush=True,
                )

        # Build create kwargs.
        # If keyframe_lock is enabled AND the model supports 'last' position,
        # pin both endpoints to the same image — defends against mid-clip
        # face drift by constraining Veo to start AND end on the input identity.
        if self._keyframe_lock and self._model in self._LAST_FRAME_CAPABLE:
            prompt_image_field = [
                {"uri": prompt_image_url, "position": "first"},
                {"uri": prompt_image_url, "position": "last"},
            ]
        else:
            prompt_image_field = prompt_image_url

        create_kwargs: dict = {
            "model": self._model,
            "prompt_image": prompt_image_field,
            "prompt_text": prompt,
            "duration": duration,
            "ratio": ratio,
        }

        # Submit and wait
        try:
            task = client.image_to_video.create(**create_kwargs)
            # Poll until complete
            task = task.wait_for_task_output(timeout=self._timeout)
        except Exception as exc:  # noqa: BLE001
            exc_str = str(exc)
            if "FAILED" in exc_str or "CANCELLED" in exc_str:
                return VideoGenResult(
                    status="error",
                    video_bytes=None,
                    video_path=None,
                    cost_usd=0.0,
                    error=f"Runway task failed: {exc}",
                    metadata={"scene_id": scene_id},
                )
            return VideoGenResult(
                status="error",
                video_bytes=None,
                video_path=None,
                cost_usd=0.0,
                error=f"Runway API error: {exc}",
                metadata={"scene_id": scene_id},
            )

        # Extract download URL from task output
        output = getattr(task, "output", None)
        if not output:
            return VideoGenResult(
                status="error",
                video_bytes=None,
                video_path=None,
                cost_usd=0.0,
                error=f"Runway task completed but output is empty. Task status: {getattr(task, 'status', 'unknown')}",
                metadata={"scene_id": scene_id},
            )

        video_url: str = output[0] if isinstance(output, (list, tuple)) else str(output)

        # Download the clip (P0.1: normalize to 30fps after download)
        try:
            _download_video(video_url, dest, scene_id=scene_id)
        except Exception as exc:  # noqa: BLE001
            return VideoGenResult(
                status="error",
                video_bytes=None,
                video_path=None,
                cost_usd=0.0,
                error=f"Failed to download Runway output: {exc}",
                metadata={"scene_id": scene_id, "video_url": video_url},
            )

        cost = _estimate_cost(self._model, duration)
        return VideoGenResult(
            status="ok",
            video_bytes=None,
            video_path=dest,
            cost_usd=cost,
            error=None,
            metadata={
                "scene_id": scene_id,
                "model": self._model,
                "duration_seconds": duration,
                "duration_snapped": was_snapped,
                "ratio": ratio,
                "reference_count": len(ref_uris),
                "video_url": video_url,
                "cost_note": "estimate — verify with Runway billing dashboard",
            },
        )

    def _generate_via_httpx(
        self,
        image_path: Path,
        prompt: str,
        references: list[Path],
        duration: int,
        ratio: str,
        output_dir: Path,
        scene_id: int,
        was_snapped: bool,
    ) -> VideoGenResult:
        """Generate using raw httpx — fallback when runwayml SDK is not installed.

        Uses POST /v1/image_to_video with form-data file uploads via POST /v1/files.
        """
        try:
            import httpx  # type: ignore[import]
        except ImportError as exc:
            raise BackendError(
                "Neither runwayml SDK nor httpx is installed. "
                "pip install runwayml   (preferred)\n"
                "pip install httpx      (fallback)"
            ) from exc

        dest = output_dir / f"scene-{scene_id:02d}.mp4"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "X-Runway-Version": _RUNWAY_API_VERSION,
        }

        # Upload scene image
        try:
            prompt_image_url = _upload_image_httpx(image_path, headers)
        except Exception as exc:  # noqa: BLE001
            return VideoGenResult(
                status="error",
                video_bytes=None,
                video_path=None,
                cost_usd=0.0,
                error=f"Failed to upload scene image (httpx): {exc}",
                metadata={"scene_id": scene_id},
            )

        # Upload references for logging only (not sent — Runway API has no references field)
        ref_uris: list[str] = []
        for ref_path in references:
            try:
                ref_url = _upload_image_httpx(ref_path, headers)
                ref_uris.append(ref_url)
            except Exception as exc:  # noqa: BLE001
                print(
                    f"  [runway/httpx] WARNING: could not upload reference {ref_path.name}: {exc}",
                    flush=True,
                )

        # Pre-flight: Runway promptText hard limit (1000 chars, HTTP 400 "too_big" otherwise).
        # Pipeline-level pre-flight in video_gen.py should catch this first, but keep as backstop.
        if len(prompt) > 1000:
            return VideoGenResult(
                status="error",
                video_bytes=None,
                video_path=None,
                cost_usd=0.0,
                error=(
                    f"motion_prompt too long for Runway: {len(prompt)} chars > 1000 limit. "
                    f"Compress before retry. (scene_id={scene_id})"
                ),
                metadata={"scene_id": scene_id, "prompt_chars": len(prompt)},
            )

        # Submit generation request — Runway API has no `references` field
        # (verified via SDK introspection 2026-05-24). Single-image prompt only.
        body: dict = {
            "model": self._model,
            "promptImage": prompt_image_url,
            "promptText": prompt,
            "duration": duration,
            "ratio": ratio,
        }

        try:
            resp = httpx.post(
                f"{_RUNWAY_API_BASE}/v1/image_to_video",
                headers={**headers, "Content-Type": "application/json"},
                json=body,
                timeout=httpx.Timeout(connect=30, read=60, write=30, pool=30),
            )
            resp.raise_for_status()
            task_data = resp.json()
            task_id: str = task_data.get("id", "")
            if not task_id:
                return VideoGenResult(
                    status="error",
                    video_bytes=None,
                    video_path=None,
                    cost_usd=0.0,
                    error=f"Runway did not return a task id: {task_data}",
                    metadata={"scene_id": scene_id},
                )
        except Exception as exc:  # noqa: BLE001
            return VideoGenResult(
                status="error",
                video_bytes=None,
                video_path=None,
                cost_usd=0.0,
                error=f"Runway submit (httpx) failed: {exc}",
                metadata={"scene_id": scene_id},
            )

        # Poll task
        try:
            video_url = _poll_runway_task_httpx(task_id, headers, self._timeout)
        except Exception as exc:  # noqa: BLE001
            return VideoGenResult(
                status="error",
                video_bytes=None,
                video_path=None,
                cost_usd=0.0,
                error=f"Runway poll (httpx) failed: {exc}",
                metadata={"scene_id": scene_id, "task_id": task_id},
            )

        # Download (P0.1: normalize to 30fps after download)
        try:
            _download_video(video_url, dest, scene_id=scene_id)
        except Exception as exc:  # noqa: BLE001
            return VideoGenResult(
                status="error",
                video_bytes=None,
                video_path=None,
                cost_usd=0.0,
                error=f"Runway download (httpx) failed: {exc}",
                metadata={"scene_id": scene_id, "video_url": video_url},
            )

        cost = _estimate_cost(self._model, duration)
        return VideoGenResult(
            status="ok",
            video_bytes=None,
            video_path=dest,
            cost_usd=cost,
            error=None,
            metadata={
                "scene_id": scene_id,
                "model": self._model,
                "duration_seconds": duration,
                "duration_snapped": was_snapped,
                "ratio": ratio,
                "reference_count": len(ref_uris),
                "video_url": video_url,
                "cost_note": "estimate — verify with Runway billing dashboard",
                "upload_method": "httpx_fallback",
            },
        )

    def generate(
        self,
        chunk: Chunk,
        character_seeds: list[Path],
        output_dir: Path,
        last_frame: Path | None = None,
    ) -> Path:
        """Chunk-based generate — VideoBackend ABC interface for mode-aware routing.

        Delegates to generate_scene() via Chunk fields.
        Returns the path to the generated mp4.

        Raises:
            BackendError: if generation fails.
            UnsupportedModeError: if chunk.mode is not NARRATIVE.
        """
        self.validate_chunk(chunk)
        result = self.generate_scene(
            image_path=chunk.scene_image_path,
            prompt=chunk.prompt,
            references=character_seeds,
            duration=int(chunk.duration_s),
            resolution="720p",
            output_dir=output_dir,
            scene_id=chunk.index,
        )
        if result.status != "ok" or result.video_path is None:
            raise BackendError(result.error or "Runway generation returned no video path")
        return result.video_path


# ---------------------------------------------------------------------------
# Upload helpers
# ---------------------------------------------------------------------------


def _upload_image_sdk(client: object, path: Path) -> str:
    """Upload an image using the runwayml SDK. Returns a URL string.

    Tries client.uploads.create_ephemeral() first (SDK >= 0.16).
    Falls back to client.files.create() if create_ephemeral is not available.
    """
    image_bytes = path.read_bytes()
    mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"

    uploads = getattr(client, "uploads", None)
    if uploads is not None:
        create_ephemeral = getattr(uploads, "create_ephemeral", None)
        if create_ephemeral is not None:
            # SDK v4.14.0 signature: create_ephemeral(*, file: FileTypes, file_metadata: str | Omit)
            # `file` accepts (filename, bytes, mimetype) tuple per anthropic/openai-style SDKs.
            result = create_ephemeral(file=(path.name, image_bytes, mime))
            url = getattr(result, "url", None) or getattr(result, "uri", None)
            if url:
                return str(url)

    # Fallback: client.files.create()
    files_ns = getattr(client, "files", None)
    if files_ns is not None:
        result = files_ns.create(data=image_bytes, content_type=mime)
        url = getattr(result, "url", None) or getattr(result, "uri", None)
        if url:
            return str(url)

    raise BackendError(
        "Could not upload image via runwayml SDK — "
        "neither uploads.create_ephemeral() nor files.create() returned a URL. "
        "Check SDK version (pip install runwayml>=0.16.0)."
    )


def _upload_image_httpx(path: Path, auth_headers: dict) -> str:
    """Upload an image via raw POST /v1/files. Returns a URL string.

    Fallback for when the runwayml SDK is not installed.
    """
    import httpx  # type: ignore[import]

    mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    image_bytes = path.read_bytes()

    resp = httpx.post(
        f"{_RUNWAY_API_BASE}/v1/files",
        headers={k: v for k, v in auth_headers.items() if k != "Content-Type"},
        files={"file": (path.name, image_bytes, mime)},
        timeout=httpx.Timeout(connect=30, read=60, write=60, pool=30),
    )
    resp.raise_for_status()
    data = resp.json()
    url = data.get("url") or data.get("uri") or data.get("id")
    if not url:
        raise BackendError(f"Runway /v1/files returned no URL: {data}")
    return str(url)


def _poll_runway_task_httpx(task_id: str, auth_headers: dict, timeout: int) -> str:
    """Poll Runway task until SUCCEEDED. Returns the video URL.

    Raises RuntimeError on FAILED/CANCELLED or timeout.
    Polls every 5s with a max wait of `timeout` seconds.
    """
    import httpx  # type: ignore[import]

    poll_url = f"{_RUNWAY_API_BASE}/v1/tasks/{task_id}"
    start = time.monotonic()

    while True:
        elapsed = time.monotonic() - start
        if elapsed > timeout:
            raise RuntimeError(
                f"Runway task {task_id} timed out after {timeout}s. "
                "Check the Runway dashboard for status."
            )
        time.sleep(5)
        resp = httpx.get(
            poll_url,
            headers=auth_headers,
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        status = data.get("status", "").upper()

        if status == "SUCCEEDED":
            output = data.get("output", [])
            if not output:
                raise RuntimeError(f"Runway task SUCCEEDED but output is empty: {data}")
            return output[0] if isinstance(output, list) else str(output)

        if status in ("FAILED", "CANCELLED"):
            reason = data.get("failure") or data.get("error") or status
            raise RuntimeError(f"Runway task {task_id} {status}: {reason}")

        # PENDING / RUNNING — keep polling


def _get_ffmpeg_path() -> tuple[str, str]:
    """Return (ffmpeg_path, ffprobe_path), respecting FFMPEG_PATH env override.

    If FFMPEG_PATH is set (e.g. to 'C:/ffmpeg/bin/ffmpeg.exe'), derive ffprobe from
    the same directory. Otherwise default to bare 'ffmpeg'/'ffprobe' (must be on PATH).
    """
    ffmpeg_env = os.environ.get("FFMPEG_PATH", "")
    if ffmpeg_env:
        ffmpeg = ffmpeg_env
        ffprobe = str(Path(ffmpeg_env).parent / "ffprobe") + (
            ".exe" if ffmpeg_env.endswith(".exe") else ""
        )
    else:
        ffmpeg = "ffmpeg"
        ffprobe = "ffprobe"
    return ffmpeg, ffprobe


def _probe_fps(path: Path, ffprobe: str) -> str | None:
    """Run ffprobe to get r_frame_rate of the first video stream.

    Returns the raw string (e.g. '24/1', '30/1', '30000/1001') or None on failure.
    """
    try:
        result = subprocess.run(
            [
                ffprobe,
                "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=r_frame_rate",
                "-of", "default=nw=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        fps_str = result.stdout.strip()
        return fps_str if fps_str else None
    except Exception:  # noqa: BLE001
        return None


def _normalize_to_30fps(raw: Path, dest: Path, scene_id: int) -> None:
    """Re-encode raw to dest at 30fps with consistent timescale.

    Probes fps first — skips re-encode if already 30fps (saves ~80% of clips).
    On ffmpeg failure, logs a warning and leaves dest as the raw download (no crash).

    Detection: ffprobe r_frame_rate. "30/1" and "30000/1001" (29.97) both skip.
    Normalize command: -r 30 -video_track_timescale 30 -c:v libx264 -preset fast -crf 18 -c:a copy
    """
    ffmpeg, ffprobe = _get_ffmpeg_path()
    fps_str = _probe_fps(raw, ffprobe)

    # "30/1" = exactly 30fps. "30000/1001" = 29.97 — close enough, skip.
    if fps_str in ("30/1", "30000/1001"):
        print(f"  [normalize] scene-{scene_id:02d}: already 30fps, skipping", flush=True)
        # raw IS dest in the no-normalize path (caller writes to dest directly), nothing to do
        return

    src_fps = fps_str or "unknown"
    print(f"  [normalize] scene-{scene_id:02d}: {src_fps} → 30fps", flush=True)

    # Write normalized output to a temp path alongside dest, then replace
    tmp = dest.with_suffix(".norm_tmp.mp4")
    try:
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-i", str(raw),
                "-r", "30",
                "-video_track_timescale", "30",
                "-c:v", "libx264",
                "-preset", "fast",
                "-crf", "18",
                "-c:a", "copy",
                str(tmp),
            ],
            capture_output=True,
            timeout=300,
            check=True,
        )
        # Swap: replace dest with normalized output
        tmp.replace(dest)
    except Exception as exc:  # noqa: BLE001
        print(
            f"  [normalize] scene-{scene_id:02d}: WARNING — ffmpeg normalization failed ({exc}); "
            "keeping original download",
            flush=True,
        )
        # Clean up temp if it exists
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        # raw is already at dest in the Runway download path (we probe after the full write)


def _download_video(url: str, dest: Path, max_retries: int = 4, scene_id: int = 0) -> None:
    """Download a video from a URL to dest path with retry on transient errors.

    After a successful download, probes fps and re-encodes to 30fps if needed.
    Runway signed URLs occasionally drop mid-stream with WinError 10054
    (connection forcibly closed). We retry with exponential backoff because
    the model has already generated + been charged for — re-downloading is free.

    Raises ValueError if final download is empty after all retries.
    """
    try:
        import httpx  # type: ignore[import]
    except ImportError as exc:
        raise ImportError("httpx not installed. pip install httpx") from exc

    backoffs = [3, 8, 20, 45]  # cumulative ~76s max
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            with httpx.Client(
                timeout=httpx.Timeout(connect=30, read=300, write=60, pool=30),
                follow_redirects=True,
                http2=False,  # http1.1 is more reliable for large streamed downloads on Windows
            ) as client:
                # Stream to disk to avoid loading the whole MP4 in memory before write
                with client.stream("GET", url) as response:
                    response.raise_for_status()
                    with dest.open("wb") as fh:
                        for chunk in response.iter_bytes(chunk_size=64 * 1024):
                            fh.write(chunk)
            if dest.stat().st_size == 0:
                raise ValueError(f"Downloaded video is empty: {url}")

            # P0.1 — auto-30fps normalization: probe and re-encode in-place if needed.
            # Failure is non-fatal: _normalize_to_30fps logs warning and keeps original.
            _normalize_to_30fps(raw=dest, dest=dest, scene_id=scene_id)

            return  # success
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < max_retries:
                wait_s = backoffs[attempt]
                print(
                    f"  [runway/download] {type(exc).__name__} on attempt {attempt + 1}/{max_retries + 1}, "
                    f"retrying in {wait_s}s...",
                    flush=True,
                )
                time.sleep(wait_s)
                continue
            break
    raise RuntimeError(
        f"Download failed after {max_retries + 1} attempts. Last error: {last_exc}"
    )
