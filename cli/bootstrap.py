"""cli/bootstrap.py — Scaffold a new music-video project directory.

Usage:
    python cli/bootstrap.py \\
        --artist your-artist \\
        --track your-track \\
        --audio /path/to/song.wav \\
        --lyrics /path/to/lyrics.txt

Creates:
    projects/<project-slug>/
        audio/<track-slug>.wav       (copied from --audio)
        lyrics.txt                   (copied or placeholder)
        refs/manifest.json           (points to brand character-sheet)
        config.yaml                  (commented placeholder)
        output/                      (empty — compose lands here)

Requires:
    brands/<artist>/brand.json to exist (created separately — see help text on error).
    brands/<artist>/character-sheet/turnaround.png is warned-not-blocked.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _slugify(text: str) -> str:
    """Convert a string to a safe filesystem slug (lowercase, hyphens)."""
    text = text.lower().strip()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python cli/bootstrap.py",
        description="Scaffold a new music-video project directory.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples:
  python cli/bootstrap.py --artist your-artist --track your-track \\
      --audio ~/Music/song.wav \\
      --lyrics ~/Music/lyrics.txt

  # Custom project slug:
  python cli/bootstrap.py --artist your-artist --track your-track \\
      --audio /path/to/audio.wav --project-slug your-artist-your-track-v2
""",
    )
    p.add_argument("--artist", required=True, help="Artist/brand name (e.g. 'your-artist')")
    p.add_argument("--track", required=True, help="Track/song name (e.g. 'your-track')")
    p.add_argument(
        "--audio",
        required=True,
        help="Absolute path to the source WAV file.",
    )
    p.add_argument(
        "--lyrics",
        default=None,
        help="Path to a .txt lyrics file. Optional — creates a placeholder if omitted.",
    )
    p.add_argument(
        "--project-slug",
        default=None,
        help=(
            "Override the auto-generated project slug. "
            "Default: <artist>-<track> (e.g. 'your-artist-your-track')."
        ),
    )
    return p


def main() -> int:
    """Scaffold the project. Returns exit code."""
    parser = _build_parser()
    args = parser.parse_args()

    artist_slug = _slugify(args.artist)
    track_slug = _slugify(args.track)
    project_slug = _slugify(args.project_slug) if args.project_slug else f"{artist_slug}-{track_slug}"

    # --- validate audio path ---
    audio_src = Path(args.audio)
    if not audio_src.exists():
        print(f"ERROR: Audio file not found: {audio_src}", file=sys.stderr)
        return 1
    if audio_src.suffix.lower() not in (".wav", ".mp3", ".flac", ".aiff", ".m4a"):
        print(
            f"WARNING: Audio file extension '{audio_src.suffix}' is unusual. "
            "The pipeline expects a WAV. Continuing — you can convert later.",
            file=sys.stderr,
        )

    # --- confirm brand exists ---
    brand_dir = _REPO_ROOT / "brands" / artist_slug
    if not brand_dir.is_dir() or not (brand_dir / "brand.json").exists():
        print(
            f"ERROR: Brand not found: {brand_dir}/\n"
            "\n"
            "Create the brand profile first:\n"
            f"  mkdir -p brands/{artist_slug}/source-refs brands/{artist_slug}/character-sheet\n"
            f"  # populate: brands/{artist_slug}/brand.json\n"
            f"  #           brands/{artist_slug}/voice.json\n"
            f"  #           brands/{artist_slug}/bio.md\n"
            f"  #           brands/{artist_slug}/source-refs/*.png\n"
            f"  # then generate: brands/{artist_slug}/character-sheet/turnaround.png\n"
            f"  #   via: python cli/sheet.py --artist {artist_slug}\n",
            file=sys.stderr,
        )
        return 1

    # --- warn if character sheet missing (non-blocking) ---
    turnaround = brand_dir / "character-sheet" / "turnaround.png"
    if not turnaround.exists():
        print(
            f"WARNING: Character sheet not found: {turnaround}\n"
            f"  seed_images stage will fail until it's present.\n"
            f"  Generate it: python cli/sheet.py --artist {artist_slug}",
            file=sys.stderr,
        )

    # --- resolve project_dir ---
    projects_root = _REPO_ROOT / "projects"
    project_dir = projects_root / project_slug

    if project_dir.exists():
        print(
            f"ERROR: Project directory already exists: {project_dir}\n"
            "  Use --project-slug to choose a different name, or remove the existing directory.",
            file=sys.stderr,
        )
        return 1

    print(f"Scaffolding: {project_dir}")

    # --- create directory structure ---
    audio_dir = project_dir / "audio"
    refs_dir = project_dir / "refs"
    output_dir = project_dir / "output"

    for d in (audio_dir, refs_dir, output_dir):
        d.mkdir(parents=True)
        print(f"  mkdir {d.relative_to(_REPO_ROOT)}")

    # --- copy audio ---
    audio_dest_name = f"{track_slug}{audio_src.suffix.lower()}"
    audio_dest = audio_dir / audio_dest_name
    shutil.copy2(str(audio_src), str(audio_dest))
    print(f"  copy  {audio_src.name} → audio/{audio_dest_name}")

    # --- lyrics ---
    lyrics_dest = project_dir / "lyrics.txt"
    lyrics_src = Path(args.lyrics) if args.lyrics else None
    if lyrics_src and lyrics_src.exists():
        shutil.copy2(str(lyrics_src), str(lyrics_dest))
        print(f"  copy  {lyrics_src.name} → lyrics.txt")
    else:
        if args.lyrics:
            print(
                f"WARNING: Lyrics file not found: {args.lyrics}. "
                "Creating placeholder instead.",
                file=sys.stderr,
            )
        lyrics_dest.write_text(
            "# Paste lyrics here (one line per phrase).\n"
            "# Used only for Whisper audit — not required for pipeline to run.\n",
            encoding="utf-8",
        )
        print("  write lyrics.txt (placeholder)")

    # --- refs/manifest.json ---
    # Path is relative from refs/ to the brand character-sheet dir.
    # brand_dir is at <repo>/brands/<artist>/
    # refs/ is at   <repo>/projects/<project>/refs/
    # Relative path: ../../brands/<artist>/character-sheet/
    manifest = {
        "character_sheet_source": f"../../../brands/{artist_slug}/character-sheet/",
        "augmenting_refs": [],
    }
    manifest_dest = refs_dir / "manifest.json"
    manifest_dest.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print("  write refs/manifest.json")

    # --- config.yaml (commented placeholder) ---
    config_dest = project_dir / "config.yaml"
    config_dest.write_text(
        f"# Project config for {project_slug}\n"
        "# All keys are optional — defaults come from config/defaults.yaml.\n"
        "# Uncomment and edit any key to override the default for this project.\n"
        "#\n"
        "# transcribe:\n"
        "#   model: medium         # tiny/base/small/medium/large\n"
        "#   language: en\n"
        "#\n"
        "# storyboard:\n"
        "#   mode: claude_brief    # claude_brief | openai_synthesis\n"
        "#   scene_duration_seconds: 8\n"
        "#\n"
        "# seed_images:\n"
        "#   size: 1536x1024\n"
        "#   quality: high\n"
        "#   smoke_test_scenes: [1, 11, 19]   # cost gate — remove for full run\n"
        "#\n"
        "# video_gen:\n"
        "#   resolution: 720p\n"
        "#   smoke_test_scenes: [1, 11, 19]   # cost gate — remove for full run\n",
        encoding="utf-8",
    )
    print("  write config.yaml")

    # --- success summary ---
    print()
    print(f"Project scaffolded: {project_dir}")
    print()
    print("Next steps:")
    print(f"  1. Review (and optionally edit) {project_dir / 'lyrics.txt'}")
    print(f"  2. python cli/run.py projects/{project_slug}/")
    print()
    print("Cost gates (uncomment in config.yaml before full run):")
    print("  seed_images.smoke_test_scenes: [1, 11, 19]  # 3 images = $1.05")
    print("  video_gen.smoke_test_scenes: [1, 11, 19]    # 3 clips = ~$1.20")

    return 0


if __name__ == "__main__":
    sys.exit(main())
