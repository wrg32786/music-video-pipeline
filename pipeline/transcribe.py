"""pipeline/transcribe.py — Lyric transcription via local Whisper (medium model).

Stage: transcribe
Reads:  project_dir/audio/<track>.wav   (first .wav found)
        project_dir/lyrics.txt           (optional — used only for audit)
Writes: project_dir/lyrics-timestamps.json

Output JSON is the raw Whisper result dict, which contains:
    {
        "text": "<full transcript>",
        "segments": [
            {
                "id": 0,
                "start": 0.45,
                "end": 3.12,
                "text": "...",
                "words": [
                    {"word": "...", "start": 0.45, "end": 0.81, "probability": 0.97},
                    ...
                ]
            },
            ...
        ],
        "language": "en"
    }

Downstream stages (storyboard, compose) read `segments[].start` / `segments[].end`
to anchor scene transitions to lyric timing.

Cost:  $0.00 (all local, CPU inference)
Time:  ~8 min on CPU for a 4-min track (FP32, medium model, Windows)
Model: openai-whisper medium (~1.5 GB, downloaded on first run to ~/.cache/whisper/)

Why not Whisper API: 25 MB file cap excludes most lossless WAV files.
Why medium not large: good accuracy on sung vocals; large is 2x slower for ~5% gain.

See also: animated-slideshow skill Step 0.5 for full rationale.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

from pipeline._audio_utils import find_audio_file
from pipeline.stage import PipelineStage, StageResult

# Divergence threshold for lyric audit warning.
# If |whisper_segments - lyrics_lines| / lyrics_lines > this, warn.
_LYRIC_AUDIT_THRESHOLD = 0.50


class TranscribeStage(PipelineStage):
    """Transcribe a .wav file to word-level lyric timestamps via local Whisper.

    Reads:
        audio/          — directory; picks the first .wav inside (sorted)
        lyrics.txt      — optional reference lyrics for audit only

    Writes:
        lyrics-timestamps.json — full Whisper result with segments + words

    Config keys consumed:
        whisper_model (str): Whisper model size. Default "medium".
                             Larger models are slower: tiny / base / small / medium / large.
    """

    name = "transcribe"
    inputs = ("audio/",)
    outputs = ("lyrics-timestamps.json",)

    def run(self, project_dir: Path, brand_dir: Path, config: dict) -> StageResult:
        if self.is_complete(project_dir):
            return StageResult(
                stage=self.name,
                status="skipped",
                outputs=list(self.outputs),
                duration_seconds=0.0,
            )

        t0 = time.monotonic()

        # --- locate audio file ---
        try:
            wav_path = find_audio_file(project_dir)
        except FileNotFoundError as exc:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=str(exc),
            )

        # --- ffmpeg PATH fix (Whisper shells out to ffmpeg; must be on PATH first) ---
        ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin is None:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=(
                    "ffmpeg not found on PATH. Install: winget install Gyan.FFmpeg  "
                    "Whisper requires ffmpeg to decode audio."
                ),
            )
        ffmpeg_dir = str(Path(ffmpeg_bin).parent)
        os.environ["PATH"] = ffmpeg_dir + os.pathsep + os.environ.get("PATH", "")

        # --- lazy whisper import (heavy dep; don't fail at module import time) ---
        try:
            import whisper  # type: ignore[import]
        except ImportError:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error="openai-whisper not installed. pip install openai-whisper",
            )

        # --- load model and transcribe ---
        model_name: str = config.get("whisper_model", "medium")
        try:
            model = whisper.load_model(model_name)
            result: dict = model.transcribe(
                str(wav_path),
                word_timestamps=True,
                verbose=False,
            )
        except Exception as exc:  # noqa: BLE001
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=f"Whisper transcription failed: {exc}",
            )

        segments = result.get("segments", [])
        segment_count = len(segments)

        # --- lyric audit (warning only — do not auto-correct) ---
        lyric_audit = _audit_lyrics(project_dir, segment_count)

        # --- write output ---
        out_path = project_dir / "lyrics-timestamps.json"
        out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False))

        return StageResult(
            stage=self.name,
            status="completed",
            outputs=["lyrics-timestamps.json"],
            duration_seconds=time.monotonic() - t0,
            cost_usd=0.0,
            metadata={
                "segment_count": segment_count,
                "model": model_name,
                "audio_file": wav_path.name,
                "lyric_audit": lyric_audit,
            },
        )


def _audit_lyrics(project_dir: Path, segment_count: int) -> str:
    """Compare Whisper segment count against lyrics.txt line count.

    Returns a human-readable audit string to surface in StageResult metadata.
    Does NOT modify the transcription output.
    """
    lyrics_path = project_dir / "lyrics.txt"
    if not lyrics_path.exists():
        return "lyrics.txt not found — skipped audit"

    lyrics_lines = [ln for ln in lyrics_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    line_count = len(lyrics_lines)

    if line_count == 0:
        return "lyrics.txt is empty — skipped audit"

    divergence = abs(segment_count - line_count) / line_count
    if divergence > _LYRIC_AUDIT_THRESHOLD:
        return (
            f"WARNING: Whisper produced {segment_count} segments vs "
            f"{line_count} lines in lyrics.txt "
            f"({divergence:.0%} divergence > {_LYRIC_AUDIT_THRESHOLD:.0%} threshold). "
            "Review lyrics-timestamps.json for missed or merged lines before storyboard."
        )

    return (
        f"OK: {segment_count} segments vs {line_count} lyrics lines "
        f"({divergence:.0%} divergence — within threshold)"
    )
