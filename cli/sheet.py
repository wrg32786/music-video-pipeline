"""cli/sheet.py — Regenerate the artist character sheet.

Thin wrapper around pipeline/generate_character_sheet.py.
Handles brand resolution, seed discovery, cost confirmation, and subprocess invocation.

Usage:
    python cli/sheet.py --artist your-artist
    python cli/sheet.py --artist your-artist --seeds seed-13,seed-04,seed-15
    python cli/sheet.py --artist your-artist --mode turnaround
    python cli/sheet.py --artist your-artist --yes   # skip confirmation prompt

Requires:
    OPENAI_API_KEY set in environment.
    brands/<artist>/source-refs/*.png  (seed images)
    brands/<artist>/brand.json         (auto-detects mode from character_sheet block)
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent

# Cost per image (one call in turnaround mode, 6 calls in multi-angle mode)
_COST_PER_IMAGE_USD = 0.35


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python cli/sheet.py",
        description="Regenerate the canonical character sheet for an artist brand.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples:
  python cli/sheet.py --artist your-artist
  python cli/sheet.py --artist your-artist --seeds seed-13,seed-04,seed-15
  python cli/sheet.py --artist your-artist --mode turnaround --yes
""",
    )
    p.add_argument("--artist", required=True, help="Artist/brand folder name under brands/")
    p.add_argument(
        "--seeds",
        default=None,
        help=(
            "Comma-separated seed image names from source-refs/ (without .png extension). "
            "Default: all PNG files in source-refs/, sorted alphabetically."
        ),
    )
    p.add_argument(
        "--mode",
        default=None,
        choices=["turnaround", "multi_angle"],
        help=(
            "Override character sheet mode. "
            "Default: auto-detect from brand.json['character_sheet'] block. "
            "  turnaround  — single call (preferred, costs $0.35). "
            "  multi_angle — 6 calls (legacy fallback, costs $2.10)."
        ),
    )
    p.add_argument(
        "--yes",
        action="store_true",
        help="Skip the cost confirmation prompt (for non-interactive use).",
    )
    return p


def _discover_seeds(source_refs_dir: Path) -> list[str]:
    """Return sorted seed names (stems without .png) from source-refs/."""
    pngs = sorted(source_refs_dir.glob("*.png"))
    return [p.stem for p in pngs]


def _detect_mode(brand_json: dict) -> str:
    """Detect sheet mode from brand.json. Returns 'turnaround' or 'multi_angle'."""
    if "character_sheet" in brand_json:
        fmt = brand_json["character_sheet"].get("format", "")
        if "turnaround" in fmt:
            return "turnaround"
    return "multi_angle"


def _cost_estimate(mode: str) -> tuple[float, int]:
    """Return (total_cost_usd, n_images) for the given mode."""
    if mode == "turnaround":
        return _COST_PER_IMAGE_USD, 1
    return _COST_PER_IMAGE_USD * 6, 6


def main() -> int:
    """Main entrypoint. Returns exit code."""
    parser = _build_parser()
    args = parser.parse_args()

    # --- validate API key early ---
    api_key = os.environ.get("OPENAI_API_KEY", "")
    if not api_key:
        print(
            "ERROR: OPENAI_API_KEY is not set.\n"
            "  Fix: export OPENAI_API_KEY=sk-...",
            file=sys.stderr,
        )
        return 1

    # --- resolve brand dir ---
    brand_dir = _REPO_ROOT / "brands" / args.artist
    if not brand_dir.is_dir():
        available = [d.name for d in (_REPO_ROOT / "brands").iterdir() if d.is_dir()]
        print(
            f"ERROR: Brand not found: {brand_dir}\n"
            f"  Available brands: {available}",
            file=sys.stderr,
        )
        return 1

    brand_json_path = brand_dir / "brand.json"
    if not brand_json_path.exists():
        print(f"ERROR: brand.json not found: {brand_json_path}", file=sys.stderr)
        return 1

    try:
        brand_json = json.loads(brand_json_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"ERROR: Could not parse brand.json: {exc}", file=sys.stderr)
        return 1

    # --- resolve mode ---
    mode = args.mode if args.mode else _detect_mode(brand_json)

    # --- resolve seeds ---
    source_refs_dir = brand_dir / "source-refs"
    if not source_refs_dir.exists():
        print(
            f"ERROR: source-refs directory not found: {source_refs_dir}\n"
            f"  Populate it with seed images (PNG files) before generating the character sheet.",
            file=sys.stderr,
        )
        return 1

    if args.seeds:
        seed_names = [s.strip() for s in args.seeds.split(",") if s.strip()]
    else:
        seed_names = _discover_seeds(source_refs_dir)

    if not seed_names:
        print(
            f"ERROR: No seed images found in {source_refs_dir}\n"
            "  Add PNG files to source-refs/ and retry.",
            file=sys.stderr,
        )
        return 1

    # Validate seeds exist
    missing_seeds: list[str] = []
    for name in seed_names:
        p = source_refs_dir / f"{name}.png"
        if not p.exists():
            missing_seeds.append(name)
    if missing_seeds:
        print(
            f"ERROR: Seed image(s) not found in {source_refs_dir}:\n"
            + "\n".join(f"  {s}.png" for s in missing_seeds),
            file=sys.stderr,
        )
        return 1

    # --- resolve output dir ---
    output_dir = brand_dir / "character-sheet"
    output_dir.mkdir(parents=True, exist_ok=True)

    # --- cost estimate + confirmation ---
    cost_usd, n_images = _cost_estimate(mode)
    print(f"Artist:  {args.artist}")
    print(f"Mode:    {mode}  ({n_images} image call(s))")
    print(f"Seeds:   {len(seed_names)} files: {seed_names[:5]}{'...' if len(seed_names) > 5 else ''}")
    print(f"Output:  {output_dir}")
    print(f"Cost:    ~${cost_usd:.2f} (gpt-image-2 high quality)")
    print()

    if not args.yes:
        try:
            answer = input("Proceed? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\nAborted.", file=sys.stderr)
            return 1
        if answer not in ("y", "yes"):
            print("Aborted.", file=sys.stderr)
            return 1

    # --- invoke generate_character_sheet.py as subprocess ---
    script = _REPO_ROOT / "pipeline" / "generate_character_sheet.py"
    if not script.exists():
        print(f"ERROR: Character sheet script not found: {script}", file=sys.stderr)
        return 1

    cmd = [
        sys.executable,
        str(script),
        "--brand", args.artist,
        "--seeds", ",".join(seed_names),
        "--output", str(output_dir),
        "--brands-root", str(_REPO_ROOT / "brands"),
    ]

    print(f"Running: {' '.join(cmd)}")
    print()

    try:
        result = subprocess.run(cmd, check=False)
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 1

    if result.returncode != 0:
        print(
            f"\nERROR: generate_character_sheet.py exited with code {result.returncode}.",
            file=sys.stderr,
        )
        return result.returncode

    print()
    print(f"Character sheet written to: {output_dir}")
    if mode == "turnaround":
        print(f"  File: {output_dir / 'turnaround.png'}")
    else:
        print(f"  Files: 01-hero-face-forward.png ... 06-silhouette-continuity.png")

    return 0


if __name__ == "__main__":
    sys.exit(main())
