"""pipeline/compose/black_fades.py — intro/outro black crossfade helpers.

Extracted verbatim from pipeline/compose.py (R1.1 un-monolith).
No logic changes — pure extraction.
"""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from .io import _ffprobe_size
from .per_clip_effects import _run_ffmpeg_clip

log = logging.getLogger(__name__)


def _prepend_intro_black(
    first_clip: Path,
    work_dir: Path,
    fade_seconds: float,
    ffmpeg_path: str = "ffmpeg",
) -> Path:
    """Prepend a black silent clip and xfade it into first_clip over fade_seconds.

    Returns path to a new clip file with the intro fade baked in.
    The black prefix clip is exactly fade_seconds long (provides the full overlap
    for the xfade). Output duration = original_duration + fade_seconds (the black
    head is consumed in the xfade overlap so net visible content is unchanged from
    the viewer's perspective — they see fade from black into the first real frame).

    FFmpeg approach:
        1. Generate a black silent source of (fade_seconds + 0.1)s.
        2. Concatenate [black][first_clip] with an xfade transition at offset=0.
           offset=0 means the xfade starts immediately (the black source ends as
           the xfade begins), producing a clean fade from black.
    """
    out_path = work_dir / f"intro_{first_clip.name}"

    # Black source duration = fade_seconds (exactly enough for the crossfade overlap)
    black_dur = fade_seconds + 0.05   # tiny pad to avoid off-by-one at boundaries

    # Probe source clip size so black source matches — prevents xfade size mismatch.
    clip_size = _ffprobe_size(first_clip)

    # Both streams must have the same fps and timebase before xfade.
    # The color source defaults to 25fps/1:25 timebase; the input clip may be
    # 30fps with a high-precision timebase (1/15360 etc). Normalize both to
    # 30fps/AVTB with fps+settb before the xfade to prevent "timebase mismatch".
    filter_complex = (
        f"color=c=black:s={clip_size}:r=30:d={black_dur:.3f},settb=AVTB[vblack];"
        f"aevalsrc=0:c=stereo:s=44100:d={black_dur:.3f}[ablack];"
        f"[0:v]fps=30,settb=AVTB[vin];"
        f"[vblack][vin]xfade=transition=fade:duration={fade_seconds:.3f}:offset=0[vout];"
        f"[ablack][0:a]acrossfade=d={fade_seconds:.3f}[aout]"
    )

    _run_ffmpeg_clip(
        ["-i", str(first_clip),
         "-filter_complex", filter_complex,
         "-map", "[vout]", "-map", "[aout]",
         "-c:v", "libx264", "-preset", "fast", "-crf", "18",
         "-c:a", "aac", "-b:a", "192k",
         str(out_path)],
        ffmpeg_path,
        label="intro_black",
    )
    return out_path


def _append_outro_black(
    last_clip: Path,
    work_dir: Path,
    fade_seconds: float,
    ffmpeg_path: str = "ffmpeg",
) -> Path:
    """Append a black silent clip and xfade into it from last_clip over fade_seconds.

    Returns path to a new clip file with the outro fade baked in.
    The black suffix clip provides the xfade target; output duration =
    original_duration + fade_seconds - fade_seconds = same visible duration,
    but the tail fades to black over fade_seconds.

    FFmpeg approach:
        1. Probe last_clip duration to compute xfade offset.
        2. Generate a black silent source of (fade_seconds + 0.1)s.
        3. Concatenate [last_clip][black] with xfade at offset=(last_dur - fade_seconds).
    """
    # Probe duration with ffprobe
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(last_clip)],
        capture_output=True, text=True,
    )
    try:
        last_dur = float(probe.stdout.strip())
    except ValueError:
        log.warning("compose: could not probe duration of %s — outro fade skipped", last_clip)
        return last_clip

    xfade_offset = max(0.0, last_dur - fade_seconds)
    black_dur = fade_seconds + 0.05

    out_path = work_dir / f"outro_{last_clip.name}"

    # Probe source clip size so black source matches — prevents xfade size mismatch.
    clip_size = _ffprobe_size(last_clip)

    # Normalize fps and timebase on both sides before xfade — same fix as _prepend_intro_black.
    filter_complex = (
        f"color=c=black:s={clip_size}:r=30:d={black_dur:.3f},settb=AVTB[vblack];"
        f"aevalsrc=0:c=stereo:s=44100:d={black_dur:.3f}[ablack];"
        f"[0:v]fps=30,settb=AVTB[vin];"
        f"[vin][vblack]xfade=transition=fade:duration={fade_seconds:.3f}:offset={xfade_offset:.3f}[vout];"
        f"[0:a][ablack]acrossfade=d={fade_seconds:.3f}:c1=tri:c2=tri[aout]"
    )

    _run_ffmpeg_clip(
        ["-i", str(last_clip),
         "-filter_complex", filter_complex,
         "-map", "[vout]", "-map", "[aout]",
         "-c:v", "libx264", "-preset", "fast", "-crf", "18",
         "-c:a", "aac", "-b:a", "192k",
         str(out_path)],
        ffmpeg_path,
        label="outro_black",
    )
    return out_path
