"""
topaz_chronos.py — Topaz Labs Chronos frame interpolation wrapper.

Uploads a video, submits a Chronos job, polls for completion, downloads result.

Usage:
    python tools/topaz_chronos.py <input.mp4> <output.mp4> [--model chronos|chronos-fast]

API flow (Topaz express path):
    POST /video/express  → requestId + upload_url
    PUT  <upload_url>    → upload binary
    PATCH /video/{id}/complete-upload/  → triggers processing
    GET  /video/{id}/status             → poll until done
    GET  <download_url>                 → save output
"""

import argparse
import os
import sys
import time
from pathlib import Path

import requests

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

BASE_URL = "https://api.topazlabs.com"

# Model IDs from Topaz OpenAPI spec
MODEL_IDS = {
    "chronos": "chr-2",       # Quality: 2 credits/GP
    "chronos-fast": "chf-3",  # Fast:    1 credit/GP
}

POLL_INTERVAL = 15   # seconds between status checks
MAX_WAIT = 3600      # 60 min hard cap (Chronos on full 268s can take 30-45 min)


def load_api_key() -> str:
    """Read TOPAZ_API_KEY from env or .env file in cwd / music-video root."""
    # 1. Already in environment
    key = os.environ.get("TOPAZ_API_KEY", "")
    if key:
        return key

    # 2. Walk up looking for .env
    search_dirs = [Path.cwd(), Path(__file__).parent.parent]
    for d in search_dirs:
        env_path = d / ".env"
        if env_path.exists():
            with open(env_path) as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("TOPAZ_API_KEY="):
                        return line.split("=", 1)[1].strip().strip('"').strip("'")

    raise RuntimeError(
        "TOPAZ_API_KEY not found in environment or .env file. "
        "Set it before running."
    )


def make_headers(api_key: str) -> dict:
    return {"X-API-Key": api_key}


# ---------------------------------------------------------------------------
# API helpers
# ---------------------------------------------------------------------------

def get_video_info(video_path: Path) -> dict:
    """Use ffprobe to extract duration, frame count, width, height, fps."""
    import subprocess, json

    cmd = [
        "ffprobe", "-v", "quiet",
        "-print_format", "json",
        "-show_streams",
        str(video_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(result.stdout)
    video_stream = next(s for s in data["streams"] if s["codec_type"] == "video")

    fps_num, fps_den = video_stream["r_frame_rate"].split("/")
    fps = float(fps_num) / float(fps_den)

    duration = float(video_stream.get("duration", 0))
    if not duration:
        # fallback: nb_frames / fps
        nb_frames = int(video_stream.get("nb_frames", 0))
        duration = nb_frames / fps if fps else 0

    return {
        "width": int(video_stream["width"]),
        "height": int(video_stream["height"]),
        "fps": fps,
        "duration": duration,
        "frame_count": int(video_stream.get("nb_frames", round(duration * fps))),
        "file_size": video_path.stat().st_size,
    }


def create_express_request(
    api_key: str,
    video_info: dict,
    model_id: str,
    target_fps: int = 60,
) -> dict:
    """
    POST /video/express — create a job and receive a pre-signed upload URL.

    Returns: {requestId, upload_url, ...}
    """
    url = f"{BASE_URL}/video/express"
    headers = make_headers(api_key)
    headers["Content-Type"] = "application/json"

    payload = {
        "source": {
            "container": "mp4",
            "size": video_info["file_size"],
            "duration": video_info["duration"],
            "frameCount": video_info["frame_count"],
            "frameRate": video_info["fps"],
            "resolution": {
                "width": video_info["width"],
                "height": video_info["height"],
            },
        },
        "filters": [
            {
                "model": model_id,
                "fps": float(target_fps),
            }
        ],
        "output": {
            "codec": "H264",
            "container": "mp4",
            "frameRate": float(target_fps),
            "audioTransfer": "Copy",
            "audioCodec": "AAC",
            "resolution": {
                "width": video_info["width"],
                "height": video_info["height"],
            },
        },
    }

    resp = requests.post(url, headers=headers, json=payload, timeout=60)
    if resp.status_code not in (200, 201):
        raise RuntimeError(
            f"Express request creation failed [{resp.status_code}]: {resp.text}"
        )
    return resp.json()


def upload_video(upload_url: str, video_path: Path) -> dict:
    """
    PUT the video binary to the pre-signed S3 URL.

    Returns upload result dict expected by complete-upload:
        {"partNumber": 1, "eTag": "<etag>"}
    The S3 response includes an ETag header; the Topaz API requires it
    in the uploadResults body of the complete-upload call.
    """
    file_size = video_path.stat().st_size
    print(f"  Uploading {file_size / 1_048_576:.1f} MB …", flush=True)

    with open(video_path, "rb") as fh:
        resp = requests.put(
            upload_url,
            data=fh,
            headers={"Content-Type": "video/mp4", "Content-Length": str(file_size)},
            timeout=600,
        )

    if resp.status_code not in (200, 204):
        raise RuntimeError(f"Upload failed [{resp.status_code}]: {resp.text[:500]}")

    etag = resp.headers.get("ETag", "").strip('"')
    print(f"  Upload complete. ETag: {etag or '(none)'}", flush=True)
    return {"partNum": 1, "eTag": etag}


def complete_upload(api_key: str, request_id: str, upload_result: dict) -> None:
    """
    PATCH /video/{requestId}/complete-upload/ — finalize upload and start processing.

    NOTE: The /video/express endpoint auto-starts processing after upload;
    complete-upload is only needed for the standard (non-express) flow.
    For express jobs this call is a no-op.
    """
    url = f"{BASE_URL}/video/{request_id}/complete-upload/"
    headers = make_headers(api_key)
    headers["Content-Type"] = "application/json"
    payload = {"uploadResults": [upload_result]}
    resp = requests.patch(url, headers=headers, json=payload, timeout=60)
    if resp.status_code == 400 and "Invalid use of endpoint" in resp.text:
        # Express jobs auto-start after upload — this is expected and safe to ignore
        print("  (Express flow: processing already started automatically.)", flush=True)
        return
    if resp.status_code not in (200, 202, 204):
        raise RuntimeError(
            f"complete-upload failed [{resp.status_code}]: {resp.text}"
        )
    print("  Processing started.", flush=True)


def poll_job_status(api_key: str, request_id: str, max_wait_seconds: int = MAX_WAIT) -> dict:
    """
    GET /video/{requestId}/status — poll until completed or failed.

    Returns the final status dict including download_url.
    """
    url = f"{BASE_URL}/video/{request_id}/status"
    headers = make_headers(api_key)
    deadline = time.time() + max_wait_seconds
    last_progress = -1

    print("  Polling job status …", flush=True)
    while time.time() < deadline:
        resp = requests.get(url, headers=headers, timeout=30)
        if resp.status_code != 200:
            raise RuntimeError(f"Status check failed [{resp.status_code}]: {resp.text}")

        data = resp.json()
        state = data.get("status", data.get("state", "unknown")).lower()
        progress = data.get("progress", 0)

        if progress != last_progress:
            print(f"  [{state}] {progress:.0f}%", flush=True)
            last_progress = progress

        if state in ("complete", "completed", "done", "succeeded", "success"):
            return data
        if state in ("failed", "error", "cancelled"):
            raise RuntimeError(f"Job failed. Status response: {data}")

        time.sleep(POLL_INTERVAL)

    raise RuntimeError(f"Job timed out after {max_wait_seconds}s. Request ID: {request_id}")


def download_result(download_url: str, output_path: Path) -> None:
    """Stream the result file to output_path."""
    print(f"  Downloading result to {output_path} …", flush=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with requests.get(download_url, stream=True, timeout=600) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("content-length", 0))
        downloaded = 0
        with open(output_path, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=1_048_576):  # 1 MB chunks
                fh.write(chunk)
                downloaded += len(chunk)
        print(f"  Downloaded {downloaded / 1_048_576:.1f} MB.", flush=True)


def get_job_metrics(api_key: str, request_id: str) -> dict:
    """GET /video/{requestId}/metrics — credits used, timing, etc."""
    url = f"{BASE_URL}/video/{request_id}/metrics"
    resp = requests.get(url, headers=make_headers(api_key), timeout=30)
    if resp.status_code == 200:
        return resp.json()
    # metrics endpoint may 404 on some plans — not fatal
    return {}


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def chronos_pass(
    input_path: Path,
    output_path: Path,
    model: str = "chronos-fast",
    target_fps: int = 60,
) -> dict:
    """
    Full upload → submit → poll → download chain.

    Returns metadata dict:
        credits_used, wall_time_seconds, output_size_bytes, request_id
    """
    if model not in MODEL_IDS:
        raise ValueError(f"Unknown model '{model}'. Choose from: {list(MODEL_IDS)}")

    api_key = load_api_key()
    model_id = MODEL_IDS[model]

    print(f"\n[Topaz Chronos] {input_path.name} → {output_path.name}")
    print(f"  Model: {model} ({model_id}), target: {target_fps}fps")

    t_start = time.time()

    # 1. Get video metadata
    print("Step 1: Probing input …")
    info = get_video_info(input_path)
    print(f"  {info['width']}x{info['height']} @ {info['fps']}fps, "
          f"{info['duration']:.1f}s, {info['file_size'] / 1_048_576:.1f} MB")

    # 2. Create express request → get upload URL
    print("Step 2: Creating Topaz job …")
    job = create_express_request(api_key, info, model_id, target_fps)
    request_id = job.get("requestId") or job.get("id") or job.get("request_id")
    # API returns uploadUrls (array) — take first element for single-part upload
    upload_urls = job.get("uploadUrls") or job.get("upload_urls") or []
    upload_url = (
        upload_urls[0]
        if upload_urls
        else job.get("upload_url") or job.get("uploadUrl")
    )

    if not request_id:
        raise RuntimeError(f"No request_id in job response: {job}")
    if not upload_url:
        raise RuntimeError(f"No upload_url in job response: {job}")

    print(f"  Job ID: {request_id}")
    print(f"  Estimated cost: {job.get('estimate', {})}")

    # 3. Upload — returns ETag needed by complete-upload
    print("Step 3: Uploading video …")
    upload_result = upload_video(upload_url, input_path)

    # 4. Trigger processing — must pass uploadResults with ETag
    print("Step 4: Completing upload / starting processing …")
    complete_upload(api_key, request_id, upload_result)

    # 5. Poll
    print("Step 5: Waiting for processing …")
    status = poll_job_status(api_key, request_id)

    # Download URL is nested: status["download"]["url"]
    download_block = status.get("download") or {}
    download_url = (
        download_block.get("url")
        or status.get("download_url")
        or status.get("downloadUrl")
        or status.get("output_url")
        or status.get("url")
    )
    if not download_url:
        raise RuntimeError(f"No download URL in completed status: {status}")

    # 6. Download
    print("Step 6: Downloading result …")
    download_result(download_url, output_path)

    t_end = time.time()
    wall_time = t_end - t_start

    # 7. Fetch metrics (best-effort)
    metrics = get_job_metrics(api_key, request_id)
    credits_used = (
        metrics.get("credits_used")
        or metrics.get("creditsUsed")
        or status.get("credits_used")
        or status.get("creditsUsed")
        or "unknown"
    )

    result = {
        "request_id": request_id,
        "credits_used": credits_used,
        "wall_time_seconds": round(wall_time, 1),
        "output_size_bytes": output_path.stat().st_size if output_path.exists() else 0,
    }

    print(f"\n[Done] wall time: {wall_time:.0f}s | credits: {credits_used} | "
          f"output: {result['output_size_bytes'] / 1_048_576:.1f} MB")
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Topaz Chronos frame interpolation (30→60fps)"
    )
    parser.add_argument("input", type=Path, help="Input video path")
    parser.add_argument("output", type=Path, help="Output video path")
    parser.add_argument(
        "--model",
        choices=["chronos", "chronos-fast"],
        default="chronos-fast",
        help="Model variant (default: chronos-fast, 1 credit/GP)",
    )
    parser.add_argument(
        "--fps",
        type=int,
        default=60,
        help="Target framerate (default: 60)",
    )
    args = parser.parse_args()

    if not args.input.exists():
        print(f"ERROR: Input file not found: {args.input}", file=sys.stderr)
        sys.exit(1)

    try:
        result = chronos_pass(args.input, args.output, model=args.model, target_fps=args.fps)
        print(f"\nMetadata: {result}")
    except RuntimeError as e:
        print(f"\nERROR: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
