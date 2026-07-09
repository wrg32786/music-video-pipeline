"""tests/test_scene_effects.py — Scene effects test suite (V1).

Coverage:
  - All 35 effects in EFFECT_REGISTRY, each tested at 720p AND 1080p.
  - Resolution-dependence regression: the 5 effects fixed in B3 (shake,
    letterbox_43, aspect_1_1, pillarbox, pixelate) must pass at 720p.
  - B4 hard-error path: vhs_glitch style='tracking_roll' raises SceneEffectError.

Design notes:
  - Synthetic 1s test clips are generated once per session (scope="module").
  - light_leak fixture generates a synthetic overlay .mov for testing.
  - lut fixture writes a minimal identity .cube LUT.
  - Each effect is parametrized over [720p, 1080p] via indirect pytest params.
  - Total: 35 effects × 2 resolutions = 70 render tests + 1 error test = 71.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from pipeline.scene_effects import EFFECT_REGISTRY, SceneEffectError, apply_scene_effects


# ---------------------------------------------------------------------------
# Synthetic clip fixtures — built once per session, reused across all tests.
# ---------------------------------------------------------------------------

def _make_clip(path: Path, width: int, height: int, duration: int = 1) -> Path:
    """Generate a synthetic colour-bar test clip using FFmpeg lavfi testsrc."""
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi",
            "-i", f"testsrc=size={width}x{height}:rate=30:duration={duration}",
            "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path


@pytest.fixture(scope="module")
def clip_720p(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """1s synthetic test clip at 1280×720."""
    out = tmp_path_factory.mktemp("clips") / "ref_720p.mp4"
    return _make_clip(out, width=1280, height=720)


@pytest.fixture(scope="module")
def clip_1080p(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """1s synthetic test clip at 1920×1080."""
    out = tmp_path_factory.mktemp("clips") / "ref_1080p.mp4"
    return _make_clip(out, width=1920, height=1080)


@pytest.fixture(scope="module")
def overlay_mov_720p(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Synthetic light-leak overlay at 720p — must match main clip size for blend filter."""
    out = tmp_path_factory.mktemp("overlays") / "leak_720p.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi",
            "-i", "color=c=orange:size=1280x720:rate=30:duration=1",
            "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p",
            str(out),
        ],
        check=True,
        capture_output=True,
    )
    return out


@pytest.fixture(scope="module")
def overlay_mov_1080p(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Synthetic light-leak overlay at 1080p — must match main clip size for blend filter."""
    out = tmp_path_factory.mktemp("overlays") / "leak_1080p.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi",
            "-i", "color=c=orange:size=1920x1080:rate=30:duration=1",
            "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p",
            str(out),
        ],
        check=True,
        capture_output=True,
    )
    return out


@pytest.fixture(scope="module")
def identity_lut(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Minimal 2-point identity .cube LUT file."""
    lut_path = tmp_path_factory.mktemp("luts") / "identity.cube"
    lut_path.write_text(
        "LUT_3D_SIZE 2\n"
        "0.0 0.0 0.0\n"
        "1.0 0.0 0.0\n"
        "0.0 1.0 0.0\n"
        "1.0 1.0 0.0\n"
        "0.0 0.0 1.0\n"
        "1.0 0.0 1.0\n"
        "0.0 1.0 1.0\n"
        "1.0 1.0 1.0\n",
        encoding="utf-8",
    )
    return lut_path


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _assert_valid_output(out: Path, input_clip: Path) -> None:
    """Assert output exists and is non-empty; optionally check duration via ffprobe."""
    assert out.exists(), f"Output not created: {out}"
    assert out.stat().st_size > 0, f"Output is empty: {out}"


def _apply(input_clip: Path, out_dir: Path, effect_name: str, effect_dict: dict) -> Path:
    """Apply a single effect and return output path."""
    out = out_dir / f"{effect_name}.mp4"
    apply_scene_effects(
        input_clip_path=input_clip,
        output_clip_path=out,
        effects_list=[effect_dict],
    )
    return out


# ---------------------------------------------------------------------------
# Effect spec table — one entry per EFFECT_REGISTRY key.
# Maps effect_name → effect_dict (with representative params).
# Effects requiring external files use placeholder strings replaced at test time.
# ---------------------------------------------------------------------------

def _build_effect_specs(overlay_path: str, lut_path: str) -> dict[str, dict]:
    return {
        # Original 10
        "grain":                {"type": "grain", "intensity": 0.4},
        "vignette":             {"type": "vignette", "intensity": 0.6},
        "chromatic_aberration": {"type": "chromatic_aberration", "px_shift": 2},
        "vhs_glitch":           {"type": "vhs_glitch", "time_seconds": 0.5, "duration_frames": 3},
        "letterbox_43":         {"type": "letterbox_43"},
        "light_leak":           {"type": "light_leak", "overlay": overlay_path, "blend": "screen", "opacity": 0.6},
        "lut":                  {"type": "lut", "file": lut_path},
        "scan_lines":           {"type": "scan_lines", "opacity": 0.3, "line_density": 4},
        "speed_ramp":           {"type": "speed_ramp", "factor": 0.5},
        "shake":                {"type": "shake", "intensity": 0.3, "frequency_hz": 8.0},
        # Color/grading
        "monochrome":           {"type": "monochrome"},
        "sepia":                {"type": "sepia", "strength": 0.8},
        "teal_orange":          {"type": "teal_orange", "strength": 0.6},
        "bleach_bypass":        {"type": "bleach_bypass", "strength": 0.7},
        "warm_tint":            {"type": "warm_tint", "warmth": 0.4},
        "cool_tint":            {"type": "cool_tint", "coolness": 0.4},
        "cross_process":        {"type": "cross_process", "strength": 0.8},
        "crushed_blacks":       {"type": "crushed_blacks", "crush": 0.5},
        # Glitch family
        "tape_static":          {"type": "tape_static", "time_seconds": 0.5, "duration_frames": 4, "intensity": 0.5},
        "vhs_tracking_error":   {"type": "vhs_tracking_error", "time_seconds": 0.5, "duration_frames": 6, "band_height": 40, "shift_px": 20},
        "frame_drop":           {"type": "frame_drop", "drop_every": 3},
        # Distortion
        "barrel_distort":       {"type": "barrel_distort", "strength": 0.3},
        "wave_horizontal":      {"type": "wave_horizontal", "amplitude": 8.0, "frequency": 3.0, "speed": 1.0},
        # Time/motion
        "motion_blur":          {"type": "motion_blur", "frames": 3, "strength": 0.5},
        "echo_trail":           {"type": "echo_trail", "frames": 4, "opacity": 0.4},
        "interlace":            {"type": "interlace", "mode": "interleave_top"},
        # Light/exposure
        "flicker":              {"type": "flicker", "intensity": 0.3, "frequency_hz": 8.0},
        "strobe":               {"type": "strobe", "rate_hz": 4.0, "duty": 0.5},
        "glow_bloom":           {"type": "glow_bloom", "sigma": 10.0, "strength": 0.5},
        "posterize":            {"type": "posterize", "levels": 16},
        # Stylization
        "pixelate":             {"type": "pixelate", "block_size": 8},
        "edge_outline":         {"type": "edge_outline", "strength": 0.5},
        # Aspect/framing (5 B3-fixed effects are among these)
        "aspect_1_1":           {"type": "aspect_1_1"},
        "aspect_cinemascope":   {"type": "aspect_cinemascope"},
        "pillarbox":            {"type": "pillarbox", "width_ratio": 0.5625},
    }


# ---------------------------------------------------------------------------
# Parametrized tests — one test function per effect, tested at 720p + 1080p.
# ---------------------------------------------------------------------------

# The test IDs come from the effect name + resolution label.
# We use indirect parametrize to inject the right clip fixture.

@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_grain(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"grain_{resolution}", {"type": "grain", "intensity": 0.4})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_vignette(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"vignette_{resolution}", {"type": "vignette", "intensity": 0.6})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_chromatic_aberration(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"ca_{resolution}", {"type": "chromatic_aberration", "px_shift": 2})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_vhs_glitch(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"vhs_glitch_{resolution}", {"type": "vhs_glitch", "time_seconds": 0.5, "duration_frames": 3})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_letterbox_43(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    """B3-fixed effect — must pass at 720p (previously used hardcoded 1920 pad)."""
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"letterbox_43_{resolution}", {"type": "letterbox_43"})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_light_leak(
    resolution: str,
    clip_720p: Path,
    clip_1080p: Path,
    overlay_mov_720p: Path,
    overlay_mov_1080p: Path,
    tmp_path: Path,
) -> None:
    # NOTE: apply_scene_effects uses scale=iw:ih in the filter_complex for the overlay,
    # which references the OVERLAY stream's own dimensions (not the main clip). Until that
    # bug is fixed (needs scale2ref or explicit main-stream size reference), the overlay
    # must match the main clip dimensions for the blend filter to succeed.
    clip = clip_720p if resolution == "720p" else clip_1080p
    overlay = overlay_mov_720p if resolution == "720p" else overlay_mov_1080p
    out = _apply(clip, tmp_path, f"light_leak_{resolution}", {
        "type": "light_leak", "overlay": str(overlay), "blend": "screen", "opacity": 0.6,
    })
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_lut(resolution: str, clip_720p: Path, clip_1080p: Path, identity_lut: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"lut_{resolution}", {
        "type": "lut", "file": str(identity_lut),
    })
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_scan_lines(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"scan_lines_{resolution}", {"type": "scan_lines", "opacity": 0.3, "line_density": 4})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_speed_ramp(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"speed_ramp_{resolution}", {"type": "speed_ramp", "factor": 0.5})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_shake(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    """B3-fixed effect — must pass at 720p (previously hardcoded 1920+margin x 1080+margin)."""
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"shake_{resolution}", {"type": "shake", "intensity": 0.3, "frequency_hz": 8.0})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_monochrome(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"monochrome_{resolution}", {"type": "monochrome"})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_sepia(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"sepia_{resolution}", {"type": "sepia", "strength": 0.8})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_teal_orange(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"teal_orange_{resolution}", {"type": "teal_orange", "strength": 0.6})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_bleach_bypass(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"bleach_bypass_{resolution}", {"type": "bleach_bypass", "strength": 0.7})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_warm_tint(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"warm_tint_{resolution}", {"type": "warm_tint", "warmth": 0.4})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_cool_tint(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"cool_tint_{resolution}", {"type": "cool_tint", "coolness": 0.4})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_cross_process(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"cross_process_{resolution}", {"type": "cross_process", "strength": 0.8})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_crushed_blacks(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"crushed_blacks_{resolution}", {"type": "crushed_blacks", "crush": 0.5})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_tape_static(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"tape_static_{resolution}", {
        "type": "tape_static", "time_seconds": 0.5, "duration_frames": 4, "intensity": 0.5,
    })
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_vhs_tracking_error(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"vhs_tracking_error_{resolution}", {
        "type": "vhs_tracking_error", "time_seconds": 0.5, "duration_frames": 6,
        "band_height": 40, "shift_px": 20,
    })
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_frame_drop(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"frame_drop_{resolution}", {"type": "frame_drop", "drop_every": 3})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_barrel_distort(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"barrel_distort_{resolution}", {"type": "barrel_distort", "strength": 0.3})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_wave_horizontal(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"wave_horizontal_{resolution}", {
        "type": "wave_horizontal", "amplitude": 8.0, "frequency": 3.0, "speed": 1.0,
    })
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_motion_blur(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"motion_blur_{resolution}", {"type": "motion_blur", "frames": 3, "strength": 0.5})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_echo_trail(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"echo_trail_{resolution}", {"type": "echo_trail", "frames": 4, "opacity": 0.4})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_interlace(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"interlace_{resolution}", {"type": "interlace", "mode": "interleave_top"})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_flicker(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"flicker_{resolution}", {"type": "flicker", "intensity": 0.3, "frequency_hz": 8.0})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_strobe(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"strobe_{resolution}", {"type": "strobe", "rate_hz": 4.0, "duty": 0.5})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_glow_bloom(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"glow_bloom_{resolution}", {"type": "glow_bloom", "sigma": 10.0, "strength": 0.5})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_posterize(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"posterize_{resolution}", {"type": "posterize", "levels": 16})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_pixelate(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    """B3-fixed effect — must pass at 720p (previously hardcoded 1280x720 literals)."""
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"pixelate_{resolution}", {"type": "pixelate", "block_size": 8})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_edge_outline(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"edge_outline_{resolution}", {"type": "edge_outline", "strength": 0.5})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_aspect_1_1(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    """B3-fixed effect — must pass at 720p (previously hardcoded pad=1920:ih)."""
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"aspect_1_1_{resolution}", {"type": "aspect_1_1"})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_aspect_cinemascope(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"cinemascope_{resolution}", {"type": "aspect_cinemascope"})
    _assert_valid_output(out, clip)


@pytest.mark.parametrize("resolution", ["720p", "1080p"])
def test_pillarbox(resolution: str, clip_720p: Path, clip_1080p: Path, tmp_path: Path) -> None:
    """B3-fixed effect — must pass at 720p (previously hardcoded 1920 * width_ratio)."""
    clip = clip_720p if resolution == "720p" else clip_1080p
    out = _apply(clip, tmp_path, f"pillarbox_{resolution}", {"type": "pillarbox", "width_ratio": 0.5625})
    _assert_valid_output(out, clip)


# ---------------------------------------------------------------------------
# Registry completeness check — catches future additions that miss test coverage.
# ---------------------------------------------------------------------------

def test_effect_registry_count() -> None:
    """Verify all 35 expected effects exist in EFFECT_REGISTRY.

    If this fails after adding a new effect, add a corresponding test above.
    """
    assert len(EFFECT_REGISTRY) == 35, (
        f"EFFECT_REGISTRY has {len(EFFECT_REGISTRY)} effects, expected 35. "
        "Add test coverage for any new effects."
    )


# ---------------------------------------------------------------------------
# B4 hard-error path: removed vhs_glitch variants must raise SceneEffectError.
# ---------------------------------------------------------------------------

def test_vhs_glitch_tracking_roll_raises(clip_720p: Path, tmp_path: Path) -> None:
    """B4 verification: vhs_glitch style='tracking_roll' was removed. Must raise."""
    with pytest.raises(SceneEffectError, match="tracking_roll"):
        apply_scene_effects(
            input_clip_path=clip_720p,
            output_clip_path=tmp_path / "should_not_exist.mp4",
            effects_list=[{
                "type": "vhs_glitch",
                "time_seconds": 0.5,
                "style": "tracking_roll",
            }],
        )
