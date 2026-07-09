"""pipeline/compose/title_overlay.py — intro title overlay rendering and compositing.

Extracted verbatim from pipeline/compose.py (R1.1 un-monolith).
No logic changes — pure extraction.
"""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Optional

from .types import ComposeError
from .io import _ffprobe_size

log = logging.getLogger(__name__)

# Avoid circular import: config is imported TYPE-ONLY here via Optional[ComposeConfig] annotation.
# We use a string annotation ('ComposeConfig') so we can import at runtime only when needed.
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from .config import ComposeConfig


def _apply_title_overlay_drawtext(
    input_path: Path,
    output_path: Path,
    title_text: str,
    duration_seconds: float = 2.0,
    fade_out_seconds: float = 0.5,
    ffmpeg_path: str = "ffmpeg",
    compose_cfg: "Optional[ComposeConfig]" = None,
) -> None:
    """Apply a simple drawtext title overlay to the first N seconds of a composed video.

    The text is centered horizontally and placed in the top third of the frame.
    It fades out over the final fade_out_seconds of the visible window.

    Alpha expression: 1.0 for t < (duration - fade_out), then linearly decays to 0.

    Font: Georgia → Times New Roman → DejaVu Serif → default (graceful fallback chain).
    Text: white with 2px black drop shadow (borderw=2).
    Size: 100px — large but not screen-dominating.

    Args:
        input_path:       Composed video (e.g. final.mp4 or concat.mp4).
        output_path:      Destination path for the overlaid video.
        title_text:       Text to display (e.g. "ARTIST NAME").
        duration_seconds: How long the title is visible (total window).
        fade_out_seconds: Duration of the alpha fade-out at the end of the window.
        ffmpeg_path:      Path to ffmpeg binary.

    Raises:
        ComposeError: if ffmpeg fails.
    """
    hold_until = duration_seconds - fade_out_seconds  # alpha = 1.0 until here
    end_t = duration_seconds                           # alpha = 0.0 after here

    # Alpha expression: hold at 1, then linear decay to 0
    alpha_expr = (
        f"if(lt(t,{hold_until:.3f}),1,"
        f"if(lt(t,{end_t:.3f}),({end_t:.3f}-t)/{fade_out_seconds:.3f},0))"
    )

    # Resolve font and size from cascade config.
    # Probe actual video height so font size is resolution-independent.
    _size_str = _ffprobe_size(input_path)  # "WxH" e.g. "1920x1080"
    _frame_h = int(_size_str.split("x")[1]) if "x" in _size_str else 1080
    if compose_cfg is not None:
        _font_path = compose_cfg.fonts.title
        _fontsize_px = round(compose_cfg.title_overlay.drawtext_size_ratio * _frame_h)
        _y_anchor = compose_cfg.title_overlay.drawtext_y_anchor
    else:
        _font_path = "C:/Windows/Fonts/arial.ttf"
        _fontsize_px = round(0.0926 * _frame_h)  # matches defaults.yaml drawtext_size_ratio
        _y_anchor = "top-third"

    # FFmpeg drawtext filter parser treats ':' as a separator.
    # Wrapping the path value in single quotes prevents the filter parser from splitting on ':'.
    # In Python subprocess (list mode), quotes are passed literally to the ffmpeg process.
    _font_escaped = _font_path.replace(":", "\\:")
    font_arg = f"fontfile='{_font_escaped}':"

    # y placement: only "top-third" is implemented; other anchors fall back to it.
    _y_expr = "h/3-text_h/2"  # top-third: vertical center of top-third region

    drawtext_filter = (
        f"drawtext="
        f"{font_arg}"
        f"text='{title_text}':"
        f"fontsize={_fontsize_px}:"
        f"fontcolor=white:"
        f"bordercolor=black@0.8:"
        f"borderw=2:"
        f"x=(w-text_w)/2:"
        f"y={_y_expr}:"
        f"enable='lt(t,{end_t:.3f})':"
        f"alpha='{alpha_expr}'"
    )

    log.info(
        "compose: title_overlay drawtext '%s' (%.1fs visible, %.1fs fade-out)",
        title_text, duration_seconds, fade_out_seconds,
    )

    _preset = compose_cfg.codec_defaults.preset if compose_cfg else "fast"
    _crf = compose_cfg.codec_defaults.crf if compose_cfg else 20

    r = subprocess.run([
        ffmpeg_path, "-y",
        "-i", str(input_path),
        "-vf", drawtext_filter,
        "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
        "-preset", _preset, "-crf", str(_crf),
        "-c:a", "copy",
        "-movflags", "+faststart",
        str(output_path),
    ], capture_output=True, text=True)

    if r.returncode != 0:
        raise ComposeError(
            f"compose: title_overlay drawtext failed:\n{r.stderr[-2000:]}"
        )

    size_mb = output_path.stat().st_size // (1024 * 1024)
    log.info("compose: title_overlay done: %s (%d MB)", output_path.name, size_mb)


def _render_intro_title_overlay(
    intro_title: dict,
    work_dir: Path,
    video_size: str = "1280x720",
    fps: int = 30,
    ffmpeg_path: str = "ffmpeg",
    compose_cfg: "ComposeConfig" = None,  # type: ignore[assignment]
) -> Optional[Path]:
    """Pre-render a transparent letter-cascade title overlay as a MOV with alpha.

    Strategy (matching _build_final_v4.py exactly):
      1. Generate a transparent (black@0.0) lavfi color source for `duration_seconds`.
      2. Apply drawtext filters per letter with per-letter alpha animation.
      3. Encode with qtrle (lossless with alpha channel) to a .mov file.

    The resulting file is cheap to composite later via overlay filter (only runs
    over 150 frames vs per-frame drawtext on the full video — ~20x faster).

    Args:
        compose_cfg: REQUIRED.  Font size and letter spacing are computed from
            compose_cfg.intro_title.font_size_ratio * video height and
            compose_cfg.intro_title.letter_spacing_ratio * video width.
            Passing None falls back to hardcoded 120px / 100px but emits a
            RuntimeWarning so callers are aware.

    Returns the path to the .mov file, or None if rendering failed.
    """
    text = str(intro_title.get("text", ""))
    if not text:
        log.warning("compose: intro_title.text is empty — skipping title overlay")
        return None

    duration = float(intro_title.get("duration_seconds", 5.0))
    fade_out_start = float(intro_title.get("fade_out_start_seconds", 4.0))
    border_w = int(intro_title.get("border_width", 1))
    border_color = str(intro_title.get("border_color", "black@0.4"))

    # Resolve cascade-driven defaults for font, size, interval, and letter spacing.
    # intro_title dict keys take priority (per-project authoring), then compose_cfg,
    # then hardcoded fallbacks that match the original values.
    _vid_w = int(video_size.split("x")[0]) if "x" in video_size else 1920
    _vid_h = int(video_size.split("x")[1]) if "x" in video_size else 1080

    if compose_cfg is not None:
        _default_size_px = round(compose_cfg.intro_title.font_size_ratio * _vid_h)
        _default_spacing_px = round(compose_cfg.intro_title.letter_spacing_ratio * _vid_w)
        _default_interval = compose_cfg.intro_title.reveal_interval_seconds
        _default_font = compose_cfg.fonts.title
    else:
        # compose_cfg is required for resolution-independent sizing.
        # These hardcoded fallbacks exist ONLY for backwards compat and will produce
        # incorrect results on non-1080p output.  Callers must pass compose_cfg.
        import warnings as _warnings
        _warnings.warn(
            "_render_intro_title_overlay called without compose_cfg — "
            "font size falls back to 120px (1080p assumption). "
            "Pass compose_cfg for resolution-independent rendering.",
            RuntimeWarning,
            stacklevel=2,
        )
        _default_size_px = round(0.1111 * _vid_h)   # matches defaults.yaml font_size_ratio
        _default_spacing_px = round(0.0521 * _vid_w)  # matches defaults.yaml letter_spacing_ratio
        _default_interval = 0.3
        _default_font = "C:/Windows/Fonts/arial.ttf"

    font_size = int(intro_title.get("font_size", _default_size_px))
    interval = float(intro_title.get("letter_reveal_interval_seconds", _default_interval))

    # Font path: "default" → cascade-resolved font, else use the provided path directly.
    font_cfg = str(intro_title.get("font", "default"))
    if font_cfg == "default":
        font = _default_font.replace(":", "\\:")
    else:
        # Escape colons for ffmpeg filter syntax
        font = font_cfg.replace(":", "\\:")

    # Letter x-offsets: use config if present, else space evenly around center.
    n = len(text)
    offsets_cfg = intro_title.get("letter_offsets_px")
    if offsets_cfg and len(offsets_cfg) == n:
        offsets = [int(x) for x in offsets_cfg]
    else:
        # Default spacing: _default_spacing_px between letters, centered at 0
        half = (n - 1) * _default_spacing_px // 2
        offsets = [i * _default_spacing_px - half for i in range(n)]

    draw_parts: list[str] = []
    for i, (letter, dx) in enumerate(zip(text, offsets)):
        t0 = i * interval
        fa = fade_out_start     # alpha hold until fade_out_start
        fb = duration           # fully faded by end of duration
        fade_dur = fb - fa
        alpha = (
            f"if(lt(t,{t0}),0,"
            f"if(lt(t,{t0 + interval}),(t-{t0})/{interval},"
            f"if(lt(t,{fa}),1,"
            f"if(lt(t,{fb}),1-(t-{fa})/{fade_dur},0))))"
        )
        draw_parts.append(
            f"drawtext=fontfile='{font}':text='{letter}':"
            f"fontcolor=white@1.0:fontsize={font_size}:"
            f"x=(w-text_w)/2+{dx}:y=(h-text_h)/2:"
            f"alpha='{alpha}':"
            f"borderw={border_w}:bordercolor={border_color}"
        )

    draw_filter = ",".join(draw_parts)
    out_path = work_dir / "intro_title_overlay.mov"

    log.info("compose: rendering %d-letter title overlay ('%s', %.1fs)", n, text, duration)

    r = subprocess.run([
        ffmpeg_path, "-y",
        "-f", "lavfi",
        "-i", f"color=c=black@0.0:s={video_size}:r={fps}:d={duration}",
        "-vf", draw_filter,
        "-c:v", "qtrle",   # lossless with alpha channel
        "-an",
        str(out_path),
    ], capture_output=True, text=True)

    if r.returncode != 0:
        log.warning(
            "compose: intro_title overlay render failed — skipping:\n%s", r.stderr[-800:]
        )
        return None

    size_kb = out_path.stat().st_size // 1024
    log.info("compose: title overlay ready: %d KB, %.1fs", size_kb, duration)
    return out_path


def _composite_intro_title(
    concat_path: Path,
    title_overlay_path: Path,
    audio_path: Path,
    output_path: Path,
    intro_title_duration: float,
    intro_fade: float,
    outro_fade: float,
    audio_fade_out_seconds: float,
    audio_total_duration: float,
    ffmpeg_path: str = "ffmpeg",
    compose_cfg: "Optional[ComposeConfig]" = None,
) -> None:
    """Composite the title overlay onto the concat video, apply fades, and mux audio.

    Matches the exact filter_complex pattern from _build_final_v4.py Step 2:
      [0:v][1:v]overlay=0:0:format=auto:enable='between(t,0,<duration>)'[mixed];
      [mixed]fade=t=in:st=0:d=<intro_fade>,fade=t=out:st=<outro_start>:d=<outro_fade>[v];
      [2:a]afade=t=in:st=0:d=<intro_fade>,afade=t=out:st=<outro_start>:d=<outro_fade>[a]

    Inputs: 0=concat_video, 1=title_overlay (transparent MOV), 2=audio.
    """
    outro_start = audio_total_duration - outro_fade

    filter_complex = (
        f"[0:v][1:v]overlay=0:0:format=auto:enable='between(t,0,{intro_title_duration})'[mixed];"
        f"[mixed]fade=t=in:st=0:d={intro_fade},fade=t=out:st={outro_start:.3f}:d={outro_fade}[v];"
        f"[2:a]afade=t=in:st=0:d={intro_fade},afade=t=out:st={outro_start:.3f}:d={audio_fade_out_seconds}[a]"
    )

    log.info(
        "compose: compositing title overlay + audio (audio_dur=%.2fs, outro_start=%.2fs)",
        audio_total_duration, outro_start,
    )

    _preset = compose_cfg.codec_defaults.preset if compose_cfg else "fast"
    _crf = compose_cfg.codec_defaults.crf if compose_cfg else 20
    _audio_codec = compose_cfg.codec_defaults.audio_codec if compose_cfg else "aac"
    _audio_bitrate = compose_cfg.codec_defaults.audio_bitrate if compose_cfg else "192k"

    r = subprocess.run([
        ffmpeg_path, "-y",
        "-i", str(concat_path),
        "-i", str(title_overlay_path),
        "-i", str(audio_path),
        "-filter_complex", filter_complex,
        "-map", "[v]", "-map", "[a]",
        # P1.8 Universal H.264 — yuv420p so consumer players can decode
        "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
        "-preset", _preset, "-crf", str(_crf),
        "-c:a", _audio_codec, "-b:a", _audio_bitrate,
        "-movflags", "+faststart",
        "-shortest",
        str(output_path),
    ], capture_output=True, text=True)

    if r.returncode != 0:
        raise ComposeError(
            f"compose: title composite failed:\n{r.stderr[-2000:]}"
        )

    size_mb = output_path.stat().st_size // (1024 * 1024)
    log.info("compose: title composite done: %s (%d MB)", output_path.name, size_mb)
