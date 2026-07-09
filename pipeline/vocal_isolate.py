"""pipeline/vocal_isolate.py — Vocal/instrumental separation via demucs.

Stage: vocal_isolate
Reads:  project_dir/audio/<track>.wav   (first .wav found)
Writes: project_dir/stems/vocals.wav
        project_dir/stems/instrumental.wav

Separation uses demucs htdemucs model (default two-stem: vocals vs. no_vocals).
The stems are used by:
  - audio_analysis:    detect vocal vs. instrumental sections from energy curves
  - (future) hedra:    lip-sync performance backend consumes vocals.wav
  - (future) storyboard: instrumental sections flag as "cut opportunity" windows

Cost:  $0.00 (all local, CPU inference)
Time:  ~5-15 min CPU for a 4-min track (depends on hardware; GPU accelerates 4-10x)
Model: htdemucs (demucs default; ~80 MB, downloaded on first run to ~/.cache/torch/)

Demucs subprocess output layout (two-stems mode):
    <output_dir>/htdemucs/<wav_stem>/vocals.wav
    <output_dir>/htdemucs/<wav_stem>/no_vocals.wav

This stage moves those to project_dir/stems/ with canonical names.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

from pipeline._audio_utils import find_audio_file
from pipeline.stage import PipelineStage, StageResult


class VocalIsolateStage(PipelineStage):
    """Separate vocals from instrumentals using demucs htdemucs model.

    Reads:
        audio/              — directory; picks the first .wav inside (sorted)

    Writes:
        stems/vocals.wav        — isolated vocal track
        stems/instrumental.wav  — instrumental (everything but vocals)

    Config keys consumed:
        demucs_model (str): demucs model name. Default "htdemucs".
        force (bool):       re-run even if stems already exist. Default False.
    """

    name = "vocal_isolate"
    inputs = ("audio/",)
    outputs = ("stems/vocals.wav", "stems/instrumental.wav")

    def run(self, project_dir: Path, brand_dir: Path, config: dict) -> StageResult:
        if self.is_complete(project_dir) and not config.get("force", False):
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

        # --- verify python is accessible (demucs runs as a subprocess module) ---
        python_bin = sys.executable  # use the same Python interpreter as the pipeline
        if not python_bin:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error="Cannot locate Python interpreter via sys.executable.",
            )

        model_name: str = config.get("demucs_model", "htdemucs")
        stems_tmp = project_dir / "stems_tmp"
        stems_tmp.mkdir(parents=True, exist_ok=True)

        # --- run demucs ---
        cmd = [
            python_bin,
            "-m",
            "demucs",
            "--two-stems=vocals",
            "-n",
            model_name,
            "-o",
            str(stems_tmp),
            str(wav_path),
        ]

        try:
            subprocess.run(
                cmd,
                check=True,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
            )
        except subprocess.CalledProcessError as exc:
            stderr_tail = (exc.stderr or "(stderr not captured — likely reader-thread crash)")[-2000:]
            stdout_tail = (exc.stdout or "")[-500:]
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=(
                    f"demucs subprocess failed (exit {exc.returncode}).\n"
                    f"stderr: {stderr_tail}\n"
                    f"stdout: {stdout_tail}\n"
                    "If demucs is not installed: pip install demucs"
                ),
            )
        except FileNotFoundError:
            return StageResult(
                stage=self.name,
                status="failed",
                outputs=[],
                duration_seconds=time.monotonic() - t0,
                error=(
                    f"Python interpreter not found at '{python_bin}'. "
                    "demucs not installed: pip install demucs"
                ),
            )

        # --- demucs output layout: stems_tmp/<model>/<wav_stem>/vocals.wav ---
        wav_stem = wav_path.stem
        demucs_out = stems_tmp / model_name / wav_stem

        vocals_src = demucs_out / "vocals.wav"
        no_vocals_src = demucs_out / "no_vocals.wav"

        for src, label in [(vocals_src, "vocals.wav"), (no_vocals_src, "no_vocals.wav")]:
            if not src.exists():
                # demucs occasionally uses the model variant name in the path; try a glob
                candidates = list(stems_tmp.glob(f"*/{wav_stem}/{src.name}"))
                if candidates:
                    src = candidates[0]
                else:
                    return StageResult(
                        stage=self.name,
                        status="failed",
                        outputs=[],
                        duration_seconds=time.monotonic() - t0,
                        error=(
                            f"demucs did not produce expected output '{label}'. "
                            f"Searched under {stems_tmp}. "
                            "Check demucs model variant or update demucs_model in config."
                        ),
                    )

        # --- move to canonical stems/ directory ---
        stems_dir = project_dir / "stems"
        stems_dir.mkdir(parents=True, exist_ok=True)

        shutil.move(str(vocals_src), str(stems_dir / "vocals.wav"))
        shutil.move(str(no_vocals_src), str(stems_dir / "instrumental.wav"))

        # --- clean up temp directory ---
        shutil.rmtree(stems_tmp, ignore_errors=True)

        # --- collect basic audio metadata from stem files ---
        meta = _stem_metadata(stems_dir)

        return StageResult(
            stage=self.name,
            status="completed",
            outputs=["stems/vocals.wav", "stems/instrumental.wav"],
            duration_seconds=time.monotonic() - t0,
            cost_usd=0.0,
            metadata={
                "model": model_name,
                "audio_file": wav_path.name,
                **meta,
            },
        )


def _stem_metadata(stems_dir: Path) -> dict:
    """Return basic file-size metadata for the produced stems.

    Does NOT load audio (avoids librosa/soundfile dependency in this stage).
    A full audio metadata read belongs in audio_analysis.
    """
    meta: dict = {}
    for stem_name in ("vocals.wav", "instrumental.wav"):
        p = stems_dir / stem_name
        if p.exists():
            meta[f"{stem_name}_bytes"] = p.stat().st_size
    return meta
