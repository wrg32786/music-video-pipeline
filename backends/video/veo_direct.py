"""backends/video/veo_direct.py — Google Veo 3.1 direct API backend.

Extracted from pipeline/video_gen.py (was inline API logic).

Auth:   GOOGLE_AI_STUDIO_API_KEY or GOOGLE_AI_API_KEY environment variable
API:    Google AI Studio generativelanguage.googleapis.com
        Submit: POST /v1beta/models/veo-3.1-generate-preview:predictLongRunning
        Poll:   GET  /v1beta/{operation_name}
        Auth:   query param ?key=<api_key>

Implementation is verified against 32 successful clips from an earlier standalone
spike (generate_clips_veo_v3.py).

Multi-image character lock:
    Veo direct API does not support multiple reference images in the same way Runway
    does. references[] is accepted for interface compatibility but currently ignored.
    Character lock at the image stage (gpt-image-2 with 3+ source refs) carries
    the identity into the scene image, which Veo then animates.
"""
from __future__ import annotations

import base64
import os
import subprocess
import time
from pathlib import Path

from .base import BackendError, VideoBackend, VideoGenResult
from .types import Chunk, VideoMode

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_VEO_API_BASE = "https://generativelanguage.googleapis.com"
_VEO_MODEL = "veo-3.1-generate-preview"
_VEO_SUBMIT_PATH = f"/v1beta/models/{_VEO_MODEL}:predictLongRunning"

_DEFAULT_POLL_INTERVAL = 10   # seconds between polls
_MAX_POLL_SECONDS = 600       # 10 minutes per scene before giving up
_MAX_POLL_INTERVAL = 60       # cap on exponential backoff

# Cost estimate for a single 8-second clip at 720p.
# Veo pricing is $0.05/sec for standard quality — verify with actual billing.
_COST_PER_VIDEO_USD = 0.40  # 8s × $0.05/s


class VeoDirectBackend(VideoBackend):
    """Google Veo 3.1 image-to-video via Google AI Studio direct API.

    Args:
        api_key:         Google AI Studio API key.
                         Reads GOOGLE_AI_STUDIO_API_KEY or GOOGLE_AI_API_KEY if not provided.
        poll_interval:   Seconds between poll requests (default 10).
        max_poll_seconds: Timeout per scene in seconds (default 600).
    """

    name: str = "veo_direct"
    supported_modes: frozenset[VideoMode] = frozenset({VideoMode.NARRATIVE})
    max_duration_s: float = 8.0

    def __init__(
        self,
        api_key: str | None = None,
        poll_interval: int = _DEFAULT_POLL_INTERVAL,
        max_poll_seconds: int = _MAX_POLL_SECONDS,
    ) -> None:
        self._api_key = api_key or (
            os.environ.get("GOOGLE_AI_STUDIO_API_KEY")
            or os.environ.get("GOOGLE_AI_API_KEY")
            or ""
        )
        if not self._api_key:
            raise BackendError(
                "Neither GOOGLE_AI_STUDIO_API_KEY nor GOOGLE_AI_API_KEY is set. "
                "Obtain a key from https://aistudio.google.com/ and export it."
            )
        self._poll_interval = poll_interval
        self._max_poll_seconds = max_poll_seconds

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
        """Generate a video clip via Veo 3.1.

        Args:
            image_path:  Scene image (PNG) from seed_images stage.
            prompt:      motion_prompt from storyboard.json.
            references:  Character seed images (accepted for interface compat;
                         Veo direct API does not support multi-image references).
            duration:    Clip length in seconds (Veo supports up to 8s).
            resolution:  Resolution key, e.g. "720p" or "1080p".
            output_dir:  Directory to write the output mp4 into.
            scene_id:    Scene index for filename: scene-{id:02d}.mp4

        Returns:
            VideoGenResult with status, video_path, cost_usd, and metadata.

        Raises:
            BackendError: on missing dependency or infrastructure failure.
        """
        try:
            import httpx  # type: ignore[import]
        except ImportError as exc:
            raise BackendError("httpx not installed. pip install httpx") from exc

        # All source images are 1536×1024 (3:2) — Veo normalises to 16:9 at 720p/1080p
        aspect_ratio = "16:9"
        dest = output_dir / f"scene-{scene_id:02d}.mp4"

        # --- submit ---
        try:
            operation_name = _submit_veo_job(
                api_key=self._api_key,
                image_path=image_path,
                motion_prompt=prompt,
                aspect_ratio=aspect_ratio,
                duration_seconds=duration,
                resolution_key=resolution,
            )
        except Exception as exc:  # noqa: BLE001
            return VideoGenResult(
                status="error",
                video_bytes=None,
                video_path=None,
                cost_usd=0.0,
                error=f"Submit failed: {exc}",
                metadata={"scene_id": scene_id},
            )

        # --- poll ---
        try:
            video_uri = _poll_veo_operation(
                api_key=self._api_key,
                operation_name=operation_name,
                poll_interval=self._poll_interval,
                max_wait=self._max_poll_seconds,
            )
        except Exception as exc:  # noqa: BLE001
            return VideoGenResult(
                status="error",
                video_bytes=None,
                video_path=None,
                cost_usd=0.0,
                error=f"Poll failed: {exc}",
                metadata={"scene_id": scene_id, "operation_id": operation_name},
            )

        # --- download (P0.1: normalize to 30fps after download) ---
        try:
            _download_video(api_key=self._api_key, uri=video_uri, dest=dest, scene_id=scene_id)
        except Exception as exc:  # noqa: BLE001
            return VideoGenResult(
                status="error",
                video_bytes=None,
                video_path=None,
                cost_usd=0.0,
                error=f"Download failed: {exc}",
                metadata={"scene_id": scene_id, "operation_id": operation_name, "video_uri": video_uri},
            )

        return VideoGenResult(
            status="ok",
            video_bytes=None,
            video_path=dest,
            cost_usd=_COST_PER_VIDEO_USD,
            error=None,
            metadata={
                "scene_id": scene_id,
                "operation_id": operation_name,
                "video_uri": video_uri,
                "duration_seconds": duration,
                "resolution": resolution,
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
            raise BackendError(result.error or "Veo generation returned no video path")
        return result.video_path


# ---------------------------------------------------------------------------
# Veo API helpers (extracted from pipeline/video_gen.py)
# ---------------------------------------------------------------------------


def _submit_veo_job(
    api_key: str,
    image_path: Path,
    motion_prompt: str,
    aspect_ratio: str,
    duration_seconds: int,
    resolution_key: str = "720p",
) -> str:
    """Submit an image-to-video job to Veo 3.1.

    Returns the operation name (used for polling).
    Raises RuntimeError on non-200 response or missing operation name.
    """
    try:
        import httpx  # type: ignore[import]
    except ImportError as exc:
        raise ImportError("httpx not installed") from exc

    image_bytes = image_path.read_bytes()
    image_b64 = base64.b64encode(image_bytes).decode("ascii")

    body = {
        "instances": [
            {
                "prompt": motion_prompt,
                "image": {
                    "bytesBase64Encoded": image_b64,
                    "mimeType": "image/png",
                },
            }
        ],
        "parameters": {
            "aspectRatio": aspect_ratio,
            "durationSeconds": duration_seconds,
            "sampleCount": 1,
            "resolution": resolution_key,
        },
    }

    url = f"{_VEO_API_BASE}{_VEO_SUBMIT_PATH}"
    response = httpx.post(
        url,
        params={"key": api_key},
        json=body,
        timeout=httpx.Timeout(connect=30, read=120, write=60, pool=30),
    )

    if response.status_code != 200:
        raise RuntimeError(
            f"Veo submit error HTTP {response.status_code}: {response.text[:500]}"
        )

    resp_json = response.json()
    operation_name: str = resp_json.get("name", "")
    if not operation_name:
        raise RuntimeError(
            f"Veo response missing 'name' (operation handle): {resp_json}"
        )
    return operation_name


def _poll_veo_operation(
    api_key: str,
    operation_name: str,
    poll_interval: int,
    max_wait: int,
) -> str:
    """Poll the Veo long-running operation until done. Returns the video URI.

    Uses exponential backoff: starts at poll_interval, doubles up to 60s.
    Raises RuntimeError on operation failure or timeout.
    """
    try:
        import httpx  # type: ignore[import]
    except ImportError as exc:
        raise ImportError("httpx not installed") from exc

    poll_url = f"{_VEO_API_BASE}/v1beta/{operation_name}"
    start = time.monotonic()
    interval = poll_interval

    while True:
        elapsed = time.monotonic() - start
        if elapsed > max_wait:
            raise RuntimeError(
                f"Veo operation timed out after {max_wait}s. Operation: {operation_name}"
            )

        time.sleep(interval)

        response = httpx.get(poll_url, params={"key": api_key}, timeout=30)
        if response.status_code != 200:
            raise RuntimeError(
                f"Veo poll error HTTP {response.status_code}: {response.text[:300]}"
            )

        resp_json = response.json()
        if not resp_json.get("done", False):
            interval = min(interval * 2, _MAX_POLL_INTERVAL)
            continue

        if "error" in resp_json:
            err = resp_json["error"]
            raise RuntimeError(f"Veo operation failed: {err.get('message', err)}")

        return _extract_video_uri(resp_json)


def _extract_video_uri(operation_result: dict) -> str:
    """Extract video URI from Veo operation response.

    Handles 3 response variants observed in the earlier standalone spike:
      1. response.generateVideoResponse.generatedSamples[].video
      2. response.generatedVideos[].video
      3. response.videos[]

    Within each variant, the video object may expose the asset at:
      .uri | .gcsUri | .fileUri | .bytesBase64Encoded
    """
    response_block = operation_result.get("response", {})

    # Safety filter check — Veo blocked by content policy (no charge per Veo docs)
    gvr = response_block.get("generateVideoResponse", {})
    if gvr.get("raiMediaFilteredCount", 0) > 0:
        reasons = gvr.get("raiMediaFilteredReasons", ["unspecified safety violation"])
        raise ValueError(f"Veo safety filter blocked the prompt: {'; '.join(reasons)[:300]}")

    # Variant 1
    samples = gvr.get("generatedSamples", [])
    if samples:
        video = samples[0].get("video") or samples[0]
        for key in ("uri", "gcsUri", "fileUri"):
            if video.get(key):
                return video[key]
        if video.get("bytesBase64Encoded"):
            return f"data:video/mp4;base64,{video['bytesBase64Encoded']}"

    # Variant 2
    gen_videos = response_block.get("generatedVideos", [])
    if gen_videos:
        video = gen_videos[0].get("video") or gen_videos[0]
        for key in ("uri", "gcsUri", "fileUri"):
            if video.get(key):
                return video[key]
        if video.get("bytesBase64Encoded"):
            return f"data:video/mp4;base64,{video['bytesBase64Encoded']}"

    # Variant 3
    videos = response_block.get("videos", [])
    if videos:
        video = videos[0]
        for key in ("uri", "gcsUri", "fileUri"):
            if video.get(key):
                return video[key]

    raise ValueError(
        f"Cannot extract video URI from Veo response. "
        f"Response keys: {list(response_block.keys())}. "
        f"First 500 chars: {str(operation_result)[:500]}"
    )


# ---------------------------------------------------------------------------
# 30fps normalization helpers (P0.1)
# ---------------------------------------------------------------------------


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


def _normalize_to_30fps(dest: Path, scene_id: int) -> None:
    """Re-encode dest to 30fps in-place if not already 30fps.

    Probes fps first — skips re-encode if already 30fps (saves ~80% of clips).
    On ffmpeg failure, logs a warning and keeps dest as-is (no crash).

    Detection: ffprobe r_frame_rate. "30/1" and "30000/1001" (29.97) both skip.
    Normalize command: -r 30 -video_track_timescale 30 -c:v libx264 -preset fast -crf 18 -c:a copy
    """
    ffmpeg, ffprobe = _get_ffmpeg_path()
    fps_str = _probe_fps(dest, ffprobe)

    # "30/1" = exactly 30fps. "30000/1001" = 29.97 — close enough, skip.
    if fps_str in ("30/1", "30000/1001"):
        print(f"  [normalize] scene-{scene_id:02d}: already 30fps, skipping", flush=True)
        return

    src_fps = fps_str or "unknown"
    print(f"  [normalize] scene-{scene_id:02d}: {src_fps} → 30fps", flush=True)

    tmp = dest.with_suffix(".norm_tmp.mp4")
    try:
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-i", str(dest),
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
        tmp.replace(dest)
    except Exception as exc:  # noqa: BLE001
        print(
            f"  [normalize] scene-{scene_id:02d}: WARNING — ffmpeg normalization failed ({exc}); "
            "keeping original download",
            flush=True,
        )
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _download_video(api_key: str, uri: str, dest: Path, scene_id: int = 0) -> None:
    """Download a video from a Veo response URI and save to dest.

    After writing, probes fps and re-encodes to 30fps if needed (P0.1).

    Three URI shapes observed from the production spike:
      1. data:video/mp4;base64,...  — base64-inlined; decode + write directly
      2. URI containing /files/{fid} — rewrite to files endpoint with alt=media
      3. Any other URI — append ?key= and GET

    Source: adapted from an earlier standalone spike script's download().
    """
    try:
        import httpx  # type: ignore[import]
    except ImportError as exc:
        raise ImportError("httpx not installed") from exc

    if uri.startswith("data:"):
        import base64 as _base64
        b64 = uri.split(",", 1)[1]
        dest.write_bytes(_base64.b64decode(b64))
    else:
        if "/files/" in uri:
            fid = uri.split("/files/")[-1].split("?")[0]
            download_url = (
                f"https://generativelanguage.googleapis.com"
                f"/v1beta/files/{fid}?alt=media&key={api_key}"
            )
            request_params = None
        elif "?" in uri:
            download_url = f"{uri}&key={api_key}"
            request_params = None
        else:
            download_url = uri
            request_params = {"key": api_key}

        with httpx.Client(
            timeout=httpx.Timeout(connect=30, read=300, write=60, pool=30),
            follow_redirects=True,
        ) as client:
            response = client.get(download_url, params=request_params)
            response.raise_for_status()
        dest.write_bytes(response.content)

    if dest.stat().st_size == 0:
        raise ValueError(f"Downloaded video is empty: {uri}")

    # P0.1 — auto-30fps normalization: probe and re-encode in-place if needed.
    # Failure is non-fatal: _normalize_to_30fps logs warning and keeps original.
    _normalize_to_30fps(dest=dest, scene_id=scene_id)
