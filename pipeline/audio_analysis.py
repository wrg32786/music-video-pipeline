"""pipeline/audio_analysis.py — Music-aware beat and energy analysis via librosa.

Stage: audio_analysis
Reads:  project_dir/audio/<track>.wav   (first .wav found — full mix, not stems)
Writes: project_dir/beat-grid.json

This is the music-aware unlock. The beat-grid is the shared clock that downstream
stages (storyboard, compose) use to snap scene cuts and visual effects to the music.

Output JSON schema (beat-grid.json):
    {
        "tempo_bpm": 87.3,           // detected tempo in beats-per-minute
        "duration_seconds": 331.0,   // total audio length
        "sample_rate": 22050,        // sample rate used for analysis
        "beats": [0.45, 1.12, ...],  // beat timestamps in seconds
        "onsets": [0.12, 0.45, ...], // onset timestamps in seconds (hits, snares, etc.)
        "energy_curve": {
            "hop_seconds": 0.1,      // time resolution of the energy curve
            "values": [0.012, ...]   // RMS energy values, one per hop_seconds interval
        },
        "drops": [
            {
                "time": 47.2,        // drop/swell timestamp in seconds
                "intensity": 0.78,   // normalized energy at peak (0.0–1.0)
                "type": "energy_spike"
            },
            ...
        ],
        "downbeats": null            // null if not available in installed librosa version
    }

Downstream consumers:
    - storyboard:    use beats[] to anchor scene transitions; drops[] to flag high-energy moments
    - compose:       use beat-grid to place FFmpeg xfade offsets on downbeats
    - (future) effects_planner: use energy_curve for brightness/contrast automation

Cost:  $0.00 (all local)
Model: librosa signal processing — no ML model, deterministic output

Analysis sample rate is fixed at 22050 Hz (sufficient for beat-tracking purposes;
loading at native rate costs 2x memory and time for no beat-tracking benefit).
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from pipeline._audio_utils import find_audio_file
from pipeline.audio_config import load_audio_config
from pipeline.stage import PipelineStage, StageResult

# Analysis constants — fixed signal-processing params, not config-driven.
# Thresholds that affect musical analysis results (bpm_ceiling, drop_energy_threshold)
# are loaded from the cascade via audio_config.load_audio_config().
_SAMPLE_RATE = 22050        # Hz; sufficient for beat tracking, saves memory vs 44100
_HOP_LENGTH = 512           # librosa default; ~23ms per frame at 22050 Hz
_ENERGY_HOP_SECONDS = 0.1   # target resolution of the downsampled energy curve
_DROP_WINDOW_SECONDS = 0.5  # look-ahead window for drop detection


class AudioAnalysisStage(PipelineStage):
    """Analyse a WAV file and emit a structured beat-grid for downstream stages.

    Reads:
        audio/          — directory; picks the first .wav inside (full mix)

    Writes:
        beat-grid.json  — tempo, beats, onsets, energy curve, drop events

    Config keys consumed:
        force (bool): re-run even if beat-grid.json already exists. Default False.
    """

    name = "audio_analysis"
    inputs = ("audio/",)
    outputs = ("beat-grid.json",)

    def run(self, project_dir: Path, brand_dir: Path, config: dict) -> StageResult:
        if self.is_complete(project_dir) and not config.get("force", False):
            return StageResult(
                stage=self.name,
                status="skipped",
                outputs=list(self.outputs),
                duration_seconds=0.0,
            )

        t0 = time.monotonic()

        # --- load audio analysis config from cascade ---
        audio_cfg = load_audio_config(brand_dir)
        bpm_ceiling = audio_cfg.bpm_ceiling
        drop_energy_threshold = audio_cfg.drop_energy_threshold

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

        # --- lazy librosa import (heavy dep; don't fail at module import time) ---
        try:
            import librosa  # type: ignore[import]
        except ImportError:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error="librosa not installed. pip install librosa",
            )

        try:
            beat_grid = _analyse(
                wav_path, librosa,
                bpm_ceiling=bpm_ceiling,
                drop_energy_threshold=drop_energy_threshold,
            )
        except Exception as exc:  # noqa: BLE001
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=f"Audio analysis failed: {exc}",
            )

        out_path = project_dir / "beat-grid.json"
        out_path.write_text(json.dumps(beat_grid, indent=2))

        return StageResult(
            stage=self.name,
            status="completed",
            outputs=["beat-grid.json"],
            duration_seconds=time.monotonic() - t0,
            cost_usd=0.0,
            metadata={
                "tempo_bpm": beat_grid["tempo_bpm"],
                "beat_count": len(beat_grid["beats"]),
                "onset_count": len(beat_grid["onsets"]),
                "drop_count": len(beat_grid["drops"]),
                "duration_seconds": beat_grid["duration_seconds"],
                "audio_file": wav_path.name,
            },
        )


# ---------------------------------------------------------------------------
# Analysis implementation — separated from the stage wrapper so it's testable
# without instantiating the full stage.
# ---------------------------------------------------------------------------


def _analyse(
    wav_path: Path,
    librosa: Any,
    *,
    bpm_ceiling: int = 130,
    drop_energy_threshold: float = 0.40,
) -> dict:
    """Load audio and compute the full beat-grid structure.

    Args:
        wav_path: path to the WAV file to analyse.
        librosa: the librosa module (passed in to allow lazy import by caller).
        bpm_ceiling: if detected BPM exceeds this value, halve it. Fixes the common
            librosa double-tempo error on tracks with strong half-time feel.
            Loaded from cascade via audio_config.load_audio_config().
        drop_energy_threshold: RMS rise fraction (0.0–1.0) required to flag a drop
            event. Loaded from cascade via audio_config.load_audio_config().

    Returns the dict that will be serialised to beat-grid.json.
    Raises on any librosa or numpy failure (caller wraps in try/except).
    """
    import numpy as np  # lazy — kept here alongside librosa (both are heavy deps)

    # Load at fixed sample rate — 22050 is sufficient for beat tracking
    y, sr = librosa.load(str(wav_path), sr=_SAMPLE_RATE)
    duration_seconds = float(len(y) / sr)

    # --- tempo + beat grid ---
    tempo_raw, beat_frames = librosa.beat.beat_track(y=y, sr=sr)
    # librosa >=0.10 returns tempo as a 0-d array; coerce to scalar
    tempo_bpm = float(np.atleast_1d(tempo_raw)[0])

    # BPM ceiling gate: librosa commonly detects double-tempo on half-time tracks.
    # If detected tempo exceeds the configured ceiling, halve it.
    if tempo_bpm > bpm_ceiling:
        import logging as _log
        _log.getLogger(__name__).info(
            "audio_analysis: tempo %.1f BPM exceeds ceiling %d — halving to %.1f BPM",
            tempo_bpm, bpm_ceiling, tempo_bpm / 2,
        )
        tempo_bpm = tempo_bpm / 2.0

    beat_times: list[float] = librosa.frames_to_time(beat_frames, sr=sr, hop_length=_HOP_LENGTH).tolist()

    # --- onset detection (sharp transients: hits, snares, attacks) ---
    onset_times: list[float] = librosa.onset.onset_detect(
        y=y, sr=sr, units="time", hop_length=_HOP_LENGTH
    ).tolist()

    # --- RMS energy curve ---
    rms_frames = librosa.feature.rms(y=y, hop_length=_HOP_LENGTH)[0]  # shape: (n_frames,)
    energy_curve = _downsample_energy(rms_frames, sr, _HOP_LENGTH, _ENERGY_HOP_SECONDS, np)

    # --- drop detection ---
    drops = _detect_drops(rms_frames, sr, _HOP_LENGTH, drop_energy_threshold, _DROP_WINDOW_SECONDS, np)

    # --- downbeats (optional — librosa version-dependent) ---
    downbeats = _try_get_downbeats(y, sr, librosa, np)

    return {
        "tempo_bpm": round(tempo_bpm, 2),
        "duration_seconds": round(duration_seconds, 3),
        "sample_rate": sr,
        "beats": [round(t, 4) for t in beat_times],
        "onsets": [round(t, 4) for t in onset_times],
        "energy_curve": {
            "hop_seconds": _ENERGY_HOP_SECONDS,
            "values": energy_curve,
        },
        "drops": drops,
        "downbeats": downbeats,
    }


def _downsample_energy(
    rms_frames: Any,
    sr: int,
    hop_length: int,
    target_hop_seconds: float,
    np: Any,
) -> list[float]:
    """Downsample the per-frame RMS array to one value per target_hop_seconds.

    Frame rate = sr / hop_length (e.g., 22050/512 ≈ 43 fps).
    We want one value per 0.1s, so average every ~4-5 frames.

    Returns a flat list of float energy values.
    """
    frame_rate = sr / hop_length
    frames_per_bucket = max(1, round(frame_rate * target_hop_seconds))

    n = len(rms_frames)
    buckets = []
    for start in range(0, n, frames_per_bucket):
        chunk = rms_frames[start : start + frames_per_bucket]
        buckets.append(round(float(np.mean(chunk)), 6))
    return buckets


def _detect_drops(
    rms_frames: Any,
    sr: int,
    hop_length: int,
    rise_threshold: float,
    window_seconds: float,
    np: Any,
) -> list[dict]:
    """Detect energy-spike drop events using a simple rise-threshold heuristic.

    A drop is flagged when the RMS energy rises by more than `rise_threshold`
    (as a fraction of the preceding baseline) over a `window_seconds` window.

    This is a 30-line heuristic — intentionally not over-engineered.
    M3+ can replace with a proper onset-strength + spectral flux combination.

    Returns list of {"time": float, "intensity": float, "type": "energy_spike"}.
    """
    frame_rate = sr / hop_length
    window_frames = max(1, int(frame_rate * window_seconds))

    # Normalise to 0-1 range for consistent intensity scores
    rms_max = float(np.max(rms_frames)) if len(rms_frames) > 0 else 1.0
    if rms_max == 0.0:
        return []
    rms_norm = rms_frames / rms_max

    drops: list[dict] = []
    n = len(rms_norm)

    i = window_frames
    while i < n:
        baseline = float(np.mean(rms_norm[max(0, i - window_frames) : i]))
        peak = float(np.max(rms_norm[i : min(n, i + window_frames)]))
        rise = (peak - baseline) / (baseline + 1e-8)  # avoid divide-by-zero

        if rise > rise_threshold:
            timestamp = i * hop_length / sr
            drops.append({
                "time": round(timestamp, 3),
                "intensity": round(peak, 4),
                "type": "energy_spike",
            })
            # Skip ahead past this drop to avoid duplicate detections
            i += window_frames
        else:
            i += 1

    return drops


def _try_get_downbeats(y: Any, sr: int, librosa: Any, np: Any) -> list[float] | None:
    """Attempt downbeat extraction via librosa beat tracker tightness trick.

    Returns a list of timestamps if successful, None if the installed librosa
    version doesn't support it or if extraction fails.

    Background: librosa.beat.beat_track() with tightness=100 and start_bpm close
    to detected tempo sometimes aligns frames to the 1-beats. This is a heuristic,
    not a true downbeat detector — treat results as advisory.
    """
    try:
        # tightness > default (100 vs 400) makes the tracker more responsive to
        # strong beats; re-run with half the frame hop for better resolution
        _, downbeat_frames = librosa.beat.beat_track(
            y=y,
            sr=sr,
            tightness=100,
            hop_length=256,
        )
        downbeat_times = librosa.frames_to_time(downbeat_frames, sr=sr, hop_length=256)
        # heuristic: keep every 4th beat as a downbeat approximation
        every_fourth = downbeat_times[::4].tolist()
        return [round(t, 4) for t in every_fourth] if every_fourth else None
    except Exception:  # noqa: BLE001
        return None
