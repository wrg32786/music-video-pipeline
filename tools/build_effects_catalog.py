"""build_effects_catalog.py — Generate a visual browser catalog of all registered effects.

Usage:
    python tools/build_effects_catalog.py [--ref <clip>] [--out <dir>] [--workers N]

This script:
  1. Trims the reference clip to 4 seconds at 1280x720 30fps.
  2. Applies each registered effect at default params to the reference clip.
  3. Writes one .mp4 per effect to the output directory.
  4. Generates an index.html grid browser (dark bg, 3 columns, video+caption).

Re-run any time new effects are added — it regenerates the full catalog.

Requirements:
    - ffmpeg on PATH
    - Run from the project root: python tools/build_effects_catalog.py
    - Source reference clip: projects/your-project/clips/scene-01.mp4
"""
from __future__ import annotations

import argparse
import html
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

DEFAULT_REF_SOURCE = "projects/your-project/clips/scene-01.mp4"
DEFAULT_OUT_DIR = "pipeline/effects_catalog"
DEFAULT_WORKERS = 4   # parallel ffmpeg jobs (IO-bound — 4 is safe)
REF_DURATION = 4      # seconds
REF_W = 1280
REF_H = 720
REF_FPS = 30
REF_NAME = "reference.mp4"

# Effects that need special param injection at catalog time (required params, no default)
EFFECT_OVERRIDES: dict[str, dict] = {
    "vhs_glitch":          {"time_seconds": 2.0, "duration_frames": 3},
    "tape_static":         {"time_seconds": 2.0, "duration_frames": 4},
    "vhs_tracking_error":  {"time_seconds": 2.0, "duration_frames": 6},
    "light_leak":          {"overlay": "pipeline/effects_catalog/assets/light-leak-demo.mov", "blend": "screen", "opacity": 0.6},
    "lut":                 {"file": "pipeline/effects_catalog/assets/grade-warm.cube"},
    "speed_ramp":          {"factor": 0.5},
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def run_ffmpeg(cmd: list[str], label: str) -> tuple[bool, str]:
    """Run ffmpeg -y + cmd. Returns (success, error_message)."""
    full = ["ffmpeg", "-y", "-loglevel", "error"] + cmd
    result = subprocess.run(full, capture_output=True)
    if result.returncode != 0:
        err = result.stderr.decode("utf-8", errors="replace").strip()
        return False, f"[{label}] {err}"
    return True, ""


def prepare_reference(source: Path, out_dir: Path) -> Path:
    """Trim and resize the source clip to the canonical reference format.

    Output: {out_dir}/reference.mp4 — 4 sec, 1280x720, 30fps, h264.
    Does not modify the source clip.
    """
    ref_path = out_dir / REF_NAME
    if ref_path.exists():
        print(f"  reference.mp4 already exists — reusing")
        return ref_path

    print(f"  trimming reference from {source.name} ...")
    ok, err = run_ffmpeg(
        [
            "-ss", "0",
            "-i", str(source),
            "-t", str(REF_DURATION),
            "-vf", f"scale={REF_W}:{REF_H}:force_original_aspect_ratio=decrease,"
                   f"pad={REF_W}:{REF_H}:(ow-iw)/2:(oh-ih)/2:black,fps={REF_FPS}",
            "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-preset", "fast", "-crf", "18",
            "-an",   # drop audio — catalog clips are silent
            str(ref_path),
        ],
        label="reference",
    )
    if not ok:
        print(f"ERROR preparing reference: {err}")
        sys.exit(1)
    print(f"  reference.mp4 ready ({ref_path.stat().st_size // 1024} KB)")
    return ref_path


def effect_to_ffmpeg_vf(effect_name: str, effect_params: dict) -> str | None:
    """Return the -vf filter string for an effect, or None if it uses -filter_complex.

    We re-use the builder directly from EFFECT_REGISTRY — avoids duplicating logic.
    """
    from pipeline.scene_effects import EFFECT_REGISTRY, SceneEffectError
    try:
        result = EFFECT_REGISTRY[effect_name](effect_params)
        # Complex effects return a marker string starting with "__" or "lut3d=" etc.
        if result.startswith("__") or result.startswith("lut3d="):
            return None  # handled separately
        return result
    except SceneEffectError as exc:
        raise RuntimeError(str(exc)) from exc


def build_effect_vf_clip(
    ref: Path,
    effect_name: str,
    params: dict,
    out_path: Path,
) -> tuple[bool, str]:
    """Apply a simple -vf effect to ref, write to out_path.

    Returns (success, error_or_empty).
    """
    try:
        vf = effect_to_ffmpeg_vf(effect_name, params)
    except RuntimeError as e:
        return False, str(e)

    if vf is None:
        # Complex effect — use the apply_scene_effects path
        return build_effect_complex_clip(ref, effect_name, params, out_path)

    ok, err = run_ffmpeg(
        [
            "-i", str(ref),
            "-vf", vf,
            "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-preset", "fast", "-crf", "18",
            "-an",
            str(out_path),
        ],
        label=effect_name,
    )
    return ok, err


def build_effect_complex_clip(
    ref: Path,
    effect_name: str,
    params: dict,
    out_path: Path,
) -> tuple[bool, str]:
    """Apply a complex effect via apply_scene_effects API."""
    from pipeline.scene_effects import apply_scene_effects, SceneEffectError
    try:
        apply_scene_effects(
            input_clip_path=ref,
            output_clip_path=out_path,
            effects_list=[{"type": effect_name, **params}],
        )
        return True, ""
    except (SceneEffectError, FileNotFoundError) as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001
        return False, f"unexpected: {exc}"


def build_light_leak_clip(
    ref: Path,
    params: dict,
    out_path: Path,
) -> tuple[bool, str]:
    """Apply light_leak directly via ffmpeg, bypassing apply_scene_effects.

    apply_scene_effects hardcodes the overlay scale to 1920:1080 (production
    size), but the catalog reference is 1280x720. This function scales the
    overlay to match the actual reference dimensions so the blend succeeds.
    """
    overlay = params.get("overlay", "")
    blend = params.get("blend", "screen")
    opacity = float(params.get("opacity", 0.6))
    fc = (
        f"[1:v]scale={REF_W}:{REF_H}[leak];"
        f"[0:v][leak]blend=all_mode={blend}:all_opacity={opacity}[out]"
    )
    return run_ffmpeg(
        [
            "-i", str(ref),
            "-i", overlay,
            "-filter_complex", fc,
            "-map", "[out]",
            "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-preset", "fast", "-crf", "18",
            "-an",
            str(out_path),
        ],
        label="light_leak",
    )


def render_one(
    ref: Path,
    effect_name: str,
    params: dict,
    out_dir: Path,
) -> tuple[str, bool, str]:
    """Render a single effect clip. Returns (name, success, note)."""
    out_path = out_dir / f"{effect_name}.mp4"
    if out_path.exists():
        return effect_name, True, "cached"

    # light_leak needs a direct ffmpeg call: apply_scene_effects hardcodes
    # the overlay scale to 1920x1080 (production size), not the catalog 1280x720.
    if effect_name == "light_leak":
        ok, err = build_light_leak_clip(ref, params, out_path)
    else:
        ok, err = build_effect_vf_clip(ref, effect_name, params, out_path)

    if ok:
        return effect_name, True, f"{out_path.stat().st_size // 1024} KB"
    else:
        return effect_name, False, err[:200]


# ---------------------------------------------------------------------------
# HTML builder
# ---------------------------------------------------------------------------

HTML_TEMPLATE = """\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Effects Catalog</title>
<style>
  *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    background: #0d0d0d;
    color: #e0e0e0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    padding: 24px;
  }}
  h1 {{
    font-size: 1.5rem;
    font-weight: 600;
    color: #fff;
    margin-bottom: 8px;
  }}
  .meta {{
    font-size: 0.8rem;
    color: #666;
    margin-bottom: 32px;
  }}
  .grid {{
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(380px, 1fr));
    gap: 20px;
  }}
  .card {{
    background: #1a1a1a;
    border: 1px solid #2a2a2a;
    border-radius: 8px;
    overflow: hidden;
  }}
  .card video {{
    width: 100%;
    display: block;
    background: #000;
  }}
  .caption {{
    padding: 10px 14px;
    display: flex;
    align-items: center;
    gap: 10px;
  }}
  .effect-name {{
    font-size: 0.85rem;
    font-weight: 600;
    font-family: "SF Mono", "Consolas", monospace;
    color: #c8e6c9;
    flex: 1;
  }}
  .badge {{
    font-size: 0.65rem;
    padding: 2px 6px;
    border-radius: 4px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }}
  .badge-ok {{ background: #1b5e20; color: #a5d6a7; }}
  .badge-fail {{ background: #b71c1c; color: #ef9a9a; }}
  .badge-skip {{ background: #3e2723; color: #bcaaa4; }}
  .fail-note {{
    font-size: 0.7rem;
    color: #ef9a9a;
    padding: 6px 14px 10px;
    word-break: break-all;
  }}
  .reference-card .caption {{ background: #1c2a1c; }}
</style>
</head>
<body>
<h1>Effects Catalog</h1>
<p class="meta">Generated from EFFECT_REGISTRY &mdash; {total} effects &mdash; {ok_count} rendered, {skip_count} skipped, {fail_count} failed</p>
<div class="grid">
{cards}
</div>
</body>
</html>
"""


def build_card_html(
    effect_name: str,
    status: str,    # "ok" | "fail" | "skip" | "reference"
    note: str = "",
    extra_class: str = "",
) -> str:
    """Build one card's HTML."""
    ename = html.escape(effect_name)

    if status in ("ok", "reference"):
        vid_src = f"{effect_name}.mp4"
        video_html = (
            f'<video controls loop muted preload="metadata" src="{vid_src}"></video>'
        )
        badge = '<span class="badge badge-ok">rendered</span>' if status == "ok" else ""
    elif status == "fail":
        video_html = (
            '<div style="height:72px;display:flex;align-items:center;'
            'justify-content:center;color:#555;font-size:0.75rem;">render failed</div>'
        )
        badge = '<span class="badge badge-fail">failed</span>'
    else:  # skip
        video_html = (
            '<div style="height:72px;display:flex;align-items:center;'
            'justify-content:center;color:#555;font-size:0.75rem;">skipped (needs asset)</div>'
        )
        badge = '<span class="badge badge-skip">skipped</span>'

    fail_note_html = ""
    if status == "fail" and note:
        fail_note_html = f'<div class="fail-note">{html.escape(note[:180])}</div>'

    cls = f"card {extra_class}".strip()
    return (
        f'<div class="{cls}">\n'
        f'  {video_html}\n'
        f'  <div class="caption">'
        f'<span class="effect-name">{ename}</span>{badge}'
        f'</div>\n'
        f'{fail_note_html}'
        f'</div>'
    )


def build_index_html(
    out_dir: Path,
    results: list[tuple[str, str, str]],   # (name, status, note)
    total_effects: int,
) -> None:
    """Write index.html to out_dir."""
    ok_count = sum(1 for _, s, _ in results if s == "ok")
    skip_count = sum(1 for _, s, _ in results if s == "skip")
    fail_count = sum(1 for _, s, _ in results if s == "fail")

    cards_html_parts: list[str] = []

    # Reference card first
    cards_html_parts.append(
        build_card_html("reference", "reference", extra_class="reference-card")
    )

    # Sort: ok first, then skip, then fail; within each group alphabetical
    sorted_results = sorted(results, key=lambda r: ({"ok": 0, "skip": 1, "fail": 2}.get(r[1], 3), r[0]))
    for name, status, note in sorted_results:
        cards_html_parts.append(build_card_html(name, status, note))

    index_html = HTML_TEMPLATE.format(
        total=total_effects,
        ok_count=ok_count,
        skip_count=skip_count,
        fail_count=fail_count,
        cards="\n".join(cards_html_parts),
    )
    idx_path = out_dir / "index.html"
    idx_path.write_text(index_html, encoding="utf-8")
    print(f"\n  index.html written: {idx_path}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(description="Build effects catalog")
    parser.add_argument("--ref", default=DEFAULT_REF_SOURCE, help="Source reference clip path")
    parser.add_argument("--out", default=DEFAULT_OUT_DIR, help="Output directory")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="Parallel FFmpeg workers")
    parser.add_argument("--force", action="store_true", help="Re-render all clips (ignore cache)")
    args = parser.parse_args()

    # Resolve paths relative to CWD (should be project root)
    ref_source = Path(args.ref)
    out_dir = Path(args.out)

    if not ref_source.exists():
        print(f"ERROR: reference source not found: {ref_source}")
        sys.exit(1)

    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"\nEffects Catalog Builder")
    print(f"  source:  {ref_source}")
    print(f"  output:  {out_dir}")
    print(f"  workers: {args.workers}")

    # Add project root to sys.path so pipeline imports work
    project_root = Path(__file__).parent.parent
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    from pipeline.scene_effects import EFFECT_REGISTRY

    # Force-remove cached clips if --force
    if args.force:
        for f in out_dir.glob("*.mp4"):
            f.unlink()
        print("  --force: cleared cached clips")

    # Step 1: prepare reference
    print("\n[1/3] Preparing reference clip ...")
    ref_path = prepare_reference(ref_source, out_dir)

    # Step 2: build render jobs
    print(f"\n[2/3] Rendering {len(EFFECT_REGISTRY)} effects ...")
    jobs: list[tuple[str, dict | None]] = []
    for name in sorted(EFFECT_REGISTRY):
        override = EFFECT_OVERRIDES.get(name, {})
        if override is None:
            # Explicitly skipped — requires external asset
            jobs.append((name, None))
        else:
            jobs.append((name, override))

    results: list[tuple[str, str, str]] = []   # (name, status, note)
    skips = [(n, p) for n, p in jobs if p is None]
    renders = [(n, p) for n, p in jobs if p is not None]

    for name, _ in skips:
        results.append((name, "skip", "requires external asset file"))
        print(f"  SKIP  {name}")

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {
            pool.submit(render_one, ref_path, name, params, out_dir): name
            for name, params in renders
        }
        for future in as_completed(futures):
            name, ok, note = future.result()
            status = "ok" if ok else "fail"
            icon = "OK" if ok else "FAIL"
            print(f"  {icon:<4}  {name:<30} {note}")
            results.append((name, status, note))

    ok_count = sum(1 for _, s, _ in results if s == "ok")
    fail_count = sum(1 for _, s, _ in results if s == "fail")
    skip_count = sum(1 for _, s, _ in results if s == "skip")

    print(f"\n  Results: {ok_count} OK / {skip_count} skipped / {fail_count} failed")

    # Step 3: build HTML
    print("\n[3/3] Building index.html ...")
    build_index_html(out_dir, results, total_effects=len(EFFECT_REGISTRY))

    print(f"\nDone. Open catalog:")
    print(f"  start \"\" \"{out_dir.resolve() / 'index.html'}\"")
    if fail_count > 0:
        print(f"\nFailed effects ({fail_count}):")
        for name, status, note in sorted(results):
            if status == "fail":
                print(f"  - {name}: {note[:120]}")


if __name__ == "__main__":
    main()
