"""
generate_character_sheet.py
===========================
Generates a canonical character sheet for any artist brand using
OpenAI gpt-image-2 /images/edits.

TWO MODES — selected automatically from brand.json:

  TurnaroundMode  (primary)
    Triggered when brand.json contains a top-level "character_sheet" block.
    Issues ONE API call using the brand's prompt_template + up to seeds_per_call
    seed images.  Output: character-sheet/turnaround.png

  MultiAngleMode  (legacy fallback)
    Triggered when no "character_sheet" block is present.
    Issues 6 separate API calls (one per TARGET_ANGLES entry).
    Output: character-sheet/01-hero-face-forward.png ... 06-silhouette-continuity.png

Usage:
    python pipeline/generate_character_sheet.py \\
        --brand your-artist \\
        --seeds seed-03,seed-13,seed-17,seed-05,seed-06,seed-09,seed-11,seed-07,seed-01,seed-18 \\
        --output brands/your-artist/character-sheet/

Requirements:
    pip install httpx pillow
    OPENAI_API_KEY must be set in the environment.
"""

import argparse
import base64
import io
import json
import os
import sys
import textwrap
from datetime import datetime, timezone
from pathlib import Path

import httpx
from PIL import Image

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

OPENAI_EDITS_URL = "https://api.openai.com/v1/images/edits"
MODEL = "gpt-image-2"
QUALITY = "high"
SEEDS_PER_CALL = 3          # default seeds per call (multi-angle mode)
MAX_IMAGE_BYTES = 3_500_000  # 3.5 MB hard limit per image (OpenAI)
JPEG_QUALITY_INITIAL = 90

# Default sizes per mode
DEFAULT_OUTPUT_SIZE = "1024x1536"   # 9:16 -- turnaround mode
LEGACY_OUTPUT_SIZE = "1536x1024"    # 3:2 landscape -- multi-angle mode

# Cost estimate per image at high quality (gpt-image-2)
COST_PER_IMAGE_USD = 0.35

# ---------------------------------------------------------------------------
# Universal aesthetic constants (appended to every multi-angle prompt)
# Not used in turnaround mode -- prompt_template is authoritative there.
# ---------------------------------------------------------------------------

UNIVERSAL_AESTHETIC = (
    "dark ethereal cinematography, low-key lighting, single cold moonlight source, "
    "deep shadow fill, cold blue-violet color grade, crushed blacks, film grain, "
    "editorial fashion photography aesthetic, matte black studio backdrop"
)

UNIVERSAL_NEGATIVE = (
    "no smile, no laughter, no warm lighting, no golden tones, no bright saturated colors, "
    "no crowds, no other people, no modern technology, no cathedral baroque pageantry, "
    "no high fantasy elements"
)

# ---------------------------------------------------------------------------
# 6 target angles -- multi-angle (legacy) mode only.
# ---------------------------------------------------------------------------

TARGET_ANGLES = [
    {
        "index": 1,
        "slug": "hero-face-forward",
        "pose_framing": (
            "Medium shot mid-thigh up, face squarely to camera, neutral contemplative expression, "
            "hands at sides"
        ),
        "wardrobe_direction": (
            "Black silk evening dress, elegant minimal styling, refined silhouette"
        ),
    },
    {
        "index": 2,
        "slug": "close-headshot",
        "pose_framing": (
            "Tight head and bare shoulders only, face slightly turned 10 degrees, eyes to camera"
        ),
        "wardrobe_direction": (
            "Black wardrobe, minimal styling -- face is the focal point"
        ),
    },
    {
        "index": 3,
        "slug": "strict-profile",
        "pose_framing": (
            "Full side view, eyes to horizon, body in profile silhouette, head and torso to mid-thigh"
        ),
        "wardrobe_direction": (
            "Black silk dress in classical profile silhouette, refined evening styling"
        ),
    },
    {
        "index": 4,
        "slug": "three-quarter",
        "pose_framing": (
            "Three-quarter body angle, looking back over shoulder toward camera, contrapposto stance"
        ),
        "wardrobe_direction": (
            "Layered black evening dress with chiffon detailing, fashion-editorial styling"
        ),
    },
    {
        "index": 5,
        "slug": "full-body-wide",
        "pose_framing": (
            "Full standing figure head to feet, slight low angle, hair flowing, fabric moving"
        ),
        "wardrobe_direction": (
            "Floor-length black gown with flowing chiffon train, high-fashion couture silhouette"
        ),
    },
    {
        "index": 6,
        "slug": "silhouette-continuity",
        "pose_framing": (
            "Full body backlit silhouette against fog and moonlight, only edges of figure visible, "
            "hair flowing"
        ),
        "wardrobe_direction": (
            "Long flowing dress shape implied through silhouette only, "
            "fabric edges defined by rim light -- wardrobe is form not detail"
        ),
    },
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def load_brand(brand_dir: Path) -> tuple[dict, dict]:
    """Load brand.json and voice.json from the brand directory."""
    brand_path = brand_dir / "brand.json"
    voice_path = brand_dir / "voice.json"
    if not brand_path.exists():
        raise FileNotFoundError(f"brand.json not found at {brand_path}")
    if not voice_path.exists():
        raise FileNotFoundError(f"voice.json not found at {voice_path}")
    with open(brand_path, encoding="utf-8") as f:
        brand = json.load(f)
    with open(voice_path, encoding="utf-8") as f:
        voice = json.load(f)
    return brand, voice


def resolve_seeds(brand_dir: Path, seed_names: list[str]) -> list[Path]:
    """Resolve seed image names to full paths under source-refs/."""
    source_refs = brand_dir / "source-refs"
    paths = []
    for name in seed_names:
        # Accept names with or without .png extension
        stem = name if not name.endswith(".png") else name[:-4]
        p = source_refs / f"{stem}.png"
        if not p.exists():
            raise FileNotFoundError(f"Seed image not found: {p}")
        paths.append(p)
    return paths


def image_to_jpeg_bytes(path: Path, max_bytes: int = MAX_IMAGE_BYTES) -> bytes:
    """
    Open a PNG, convert to JPEG, compress until under max_bytes.
    Returns raw JPEG bytes.
    """
    img = Image.open(path).convert("RGB")
    quality = JPEG_QUALITY_INITIAL
    while quality >= 60:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        data = buf.getvalue()
        if len(data) <= max_bytes:
            return data
        quality -= 10
    raise ValueError(
        f"Cannot compress {path.name} below {max_bytes} bytes even at JPEG quality 60"
    )


def call_openai_edits(
    seed_paths: list[Path],
    prompt: str,
    api_key: str,
    size: str = LEGACY_OUTPUT_SIZE,
    timeout: int = 120,
) -> tuple[dict, list[int]]:
    """
    Call POST /v1/images/edits with the supplied seed images.

    Args:
        seed_paths: List of seed image paths to send.
        prompt:     Generation prompt.
        api_key:    OpenAI API key.
        size:       Output image dimensions string (e.g. "1024x1536").
                    Defaults to LEGACY_OUTPUT_SIZE for backward compatibility.
        timeout:    HTTP timeout in seconds.

    Returns:
        (response_json, compressed_sizes_bytes)
    """
    headers = {"Authorization": f"Bearer {api_key}"}

    files = []
    compressed_sizes = []
    for path in seed_paths:
        jpeg_bytes = image_to_jpeg_bytes(path)
        compressed_sizes.append(len(jpeg_bytes))
        files.append(("image[]", (path.stem + ".jpg", jpeg_bytes, "image/jpeg")))

    data = {
        "model": MODEL,
        "prompt": prompt,
        "size": size,
        "quality": QUALITY,
        "n": "1",
    }

    response = httpx.post(
        OPENAI_EDITS_URL,
        headers=headers,
        data=data,
        files=files,
        timeout=timeout,
    )

    if response.status_code != 200:
        raise RuntimeError(
            f"OpenAI API error {response.status_code}: {response.text}"
        )

    return response.json(), compressed_sizes


def save_image_from_response(response_json: dict, output_path: Path) -> str:
    """
    Extract image from response (b64_json or url) and save as PNG.
    Returns the format used ('b64_json' or 'url').
    """
    data = response_json.get("data", [])
    if not data:
        raise ValueError(f"No data in response: {response_json}")

    item = data[0]

    if "b64_json" in item:
        image_bytes = base64.b64decode(item["b64_json"])
        output_path.write_bytes(image_bytes)
        return "b64_json"
    elif "url" in item:
        url = item["url"]
        with httpx.Client() as client:
            img_response = client.get(url, timeout=60)
            img_response.raise_for_status()
        output_path.write_bytes(img_response.content)
        return "url"
    else:
        raise ValueError(f"Unknown response format -- no b64_json or url in: {item}")


def build_prompt(brand: dict, angle: dict) -> str:
    """
    Compose the full generation prompt for a single angle (multi-angle mode only).

    Structure:
        CHARACTER_LOCK | POSE | WARDROBE | AESTHETIC | NEGATIVE
    """
    char = brand["character_descriptors"]
    character_lock = char["physical_signature"]

    prompt_parts = [
        f"CHARACTER: {character_lock}",
        f"POSE AND FRAMING: {angle['pose_framing']}",
        f"WARDROBE: {angle['wardrobe_direction']}",
        f"AESTHETIC: {UNIVERSAL_AESTHETIC}",
        f"AVOID: {UNIVERSAL_NEGATIVE}",
    ]
    return ". ".join(prompt_parts)


# ---------------------------------------------------------------------------
# Manifest helpers
# ---------------------------------------------------------------------------

def load_manifest(manifest_path: Path) -> dict:
    if manifest_path.exists():
        with open(manifest_path, encoding="utf-8") as f:
            return json.load(f)
    return {"generated": [], "total_cost_usd": 0.0}


def save_manifest(manifest_path: Path, manifest: dict) -> None:
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)


def append_generation_log(log_path: Path, entry: str) -> None:
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(entry + "\n")


# ---------------------------------------------------------------------------
# Mode: TurnaroundMode
# ---------------------------------------------------------------------------

def run_turnaround_mode(
    brand: dict,
    brand_dir: Path,
    seed_paths: list[Path],
    output_dir: Path,
    api_key: str,
) -> list[dict]:
    """
    Single-call turnaround board generation.

    Reads character_sheet config from brand.json:
        format          -- informational label (e.g. "turnaround_9x16")
        output_size     -- image dimensions string, default DEFAULT_OUTPUT_SIZE
        seeds_per_call  -- how many seeds to pass, default 6
        prompt_template -- verbatim prompt; used exactly as written

    Slices seed_paths[:seeds_per_call] -- first N seeds in the pool.

    Returns a list with one manifest entry dict.
    """
    cfg = brand["character_sheet"]
    prompt = cfg["prompt_template"]
    size = cfg.get("output_size", DEFAULT_OUTPUT_SIZE)
    seeds_per_call = cfg.get("seeds_per_call", min(6, len(seed_paths)))
    selected_seeds = seed_paths[:seeds_per_call]

    output_path = output_dir / "turnaround.png"

    print(f"  Mode: turnaround | Size: {size} | Seeds: {len(selected_seeds)}")
    print(f"  Seeds: {[p.name for p in selected_seeds]}")
    print(f"  Prompt ({len(prompt)} chars): {prompt[:120]}...")

    response_json, compressed_sizes = call_openai_edits(
        selected_seeds, prompt, api_key, size=size, timeout=300
    )

    fmt = save_image_from_response(response_json, output_path)
    print(f"  Saved: {output_path.name} (format: {fmt})")

    api_id = response_json.get("id", "unknown")

    entry = {
        "mode": "turnaround",
        "format": cfg["format"],
        "filename": "turnaround.png",
        "seeds_used": [p.name for p in selected_seeds],
        "compressed_seed_sizes_bytes": compressed_sizes,
        "prompt": prompt,
        "model": MODEL,
        "size": size,
        "quality": QUALITY,
        "api_response_id": api_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "cost_usd": COST_PER_IMAGE_USD,
    }
    return [entry]


# ---------------------------------------------------------------------------
# Mode: MultiAngleMode (legacy)
# ---------------------------------------------------------------------------

def run_multi_angle_mode(
    brand: dict,
    brand_dir: Path,
    seed_paths: list[Path],
    output_dir: Path,
    api_key: str,
    already_generated: set[str],
    manifest: dict,
    manifest_path: Path,
    log_path: Path,
    run_timestamp: str,
) -> tuple[list[dict], list[dict]]:
    """
    Legacy 6-angle generation -- one API call per angle.

    Returns (entries, failures) where each item in entries is a manifest dict
    and each item in failures is {slug, prompt, error}.

    Persists manifest after each successful generation for resumability.
    """
    entries = []
    failures = []

    for angle in TARGET_ANGLES:
        slug = angle["slug"]
        index = angle["index"]
        output_filename = f"{index:02d}-{slug}.png"
        output_path = output_dir / output_filename

        if slug in already_generated and output_path.exists():
            print(f"  [{index}/6] {slug} -- already exists, skipping.")
            continue

        # Deterministic spread across seed pool
        step = max(1, len(seed_paths) // SEEDS_PER_CALL)
        selected_seeds = [
            seed_paths[i * step % len(seed_paths)]
            for i in range(SEEDS_PER_CALL)
        ]

        prompt = build_prompt(brand, angle)

        print(f"\n  [{index}/6] Generating: {slug}")
        print(f"    Seeds: {[p.name for p in selected_seeds]}")
        print(f"    Prompt ({len(prompt)} chars):")
        print(textwrap.indent(textwrap.fill(prompt, 90), "      "))

        try:
            response_json, compressed_sizes = call_openai_edits(
                selected_seeds,
                prompt,
                api_key,
                size=LEGACY_OUTPUT_SIZE,
            )
        except RuntimeError as e:
            print(f"\n  FAILED [{slug}]: {e}", file=sys.stderr)
            failures.append({"slug": slug, "prompt": prompt, "error": str(e)})
            print("  Stopping -- review failure before retrying.", file=sys.stderr)
            break

        fmt = save_image_from_response(response_json, output_path)
        print(f"    Saved: {output_path.name} (format: {fmt})")

        api_id = response_json.get("id", "unknown")
        entry = {
            "slug": slug,
            "index": index,
            "filename": output_filename,
            "seeds_used": [p.name for p in selected_seeds],
            "compressed_seed_sizes_bytes": compressed_sizes,
            "prompt": prompt,
            "model": MODEL,
            "size": LEGACY_OUTPUT_SIZE,
            "quality": QUALITY,
            "api_response_id": api_id,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "cost_usd": COST_PER_IMAGE_USD,
        }
        entries.append(entry)

        # Persist manifest after each angle (resumable)
        manifest.setdefault("generated", []).append(entry)
        manifest["total_cost_usd"] = round(
            sum(e.get("cost_usd", 0) for e in manifest["generated"]), 4
        )
        save_manifest(manifest_path, manifest)

        log_line = (
            f"| {run_timestamp[:10]} | {brand['name']} | {slug} "
            f"| seeds: {[p.stem for p in selected_seeds]} "
            f"| cost: ${COST_PER_IMAGE_USD:.2f} | id: {api_id} |"
        )
        append_generation_log(log_path, log_line)

    return entries, failures


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Generate a canonical character sheet for an artist brand. "
            "Uses TurnaroundMode (single call) when brand.json has a 'character_sheet' block; "
            "falls back to MultiAngleMode (6 calls) otherwise."
        )
    )
    parser.add_argument(
        "--brand",
        required=True,
        help="Brand/artist folder name under brands/ (e.g. 'your-artist')",
    )
    parser.add_argument(
        "--seeds",
        required=True,
        help="Comma-separated seed image names from source-refs/ (without .png)",
    )
    parser.add_argument(
        "--output",
        required=True,
        help="Output directory for generated PNGs and manifest",
    )
    parser.add_argument(
        "--brands-root",
        default=None,
        help="Root of the brands/ directory (default: auto-detect from script location)",
    )
    args = parser.parse_args()

    # --- API key ---
    api_key = os.environ.get("OPENAI_API_KEY", "")
    if not api_key:
        print("ERROR: OPENAI_API_KEY environment variable is not set.", file=sys.stderr)
        sys.exit(1)

    # --- Paths ---
    script_dir = Path(__file__).resolve().parent
    repo_root = script_dir.parent  # pipeline/ is one level under repo root
    brands_root = Path(args.brands_root) if args.brands_root else repo_root / "brands"
    brand_dir = brands_root / args.brand
    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)

    manifest_path = output_dir / "manifest.json"
    log_path = output_dir / "generation-log.md"

    # --- Load brand ---
    print(f"Loading brand: {brand_dir}")
    brand, voice = load_brand(brand_dir)

    # --- Resolve seeds ---
    seed_names = [s.strip() for s in args.seeds.split(",") if s.strip()]
    all_seed_paths = resolve_seeds(brand_dir, seed_names)
    print(f"Seed pool: {len(all_seed_paths)} images")

    # --- Load or init manifest ---
    manifest = load_manifest(manifest_path)
    already_generated = {
        e.get("slug", e.get("filename", ""))
        for e in manifest.get("generated", [])
    }

    run_timestamp = datetime.now(timezone.utc).isoformat()
    run_total_cost = 0.0
    failures: list[dict] = []

    # --- Mode decision ---
    if "character_sheet" in brand:
        print(f"\nMode: TurnaroundMode (brand.json has character_sheet block)")
        entries = run_turnaround_mode(
            brand, brand_dir, all_seed_paths, output_dir, api_key
        )

        for entry in entries:
            manifest.setdefault("generated", []).append(entry)
            run_total_cost += entry["cost_usd"]
        manifest["total_cost_usd"] = round(
            sum(e.get("cost_usd", 0) for e in manifest["generated"]), 4
        )
        save_manifest(manifest_path, manifest)

        e = entries[0]
        log_line = (
            f"| {run_timestamp[:10]} | {brand['name']} | turnaround "
            f"| seeds: {[Path(s).stem for s in e['seeds_used']]} "
            f"| cost: ${e['cost_usd']:.2f} | id: {e['api_response_id']} |"
        )
        append_generation_log(log_path, log_line)

    else:
        print(f"\nMode: MultiAngleMode (no character_sheet block -- legacy 6-angle fallback)")
        entries, failures = run_multi_angle_mode(
            brand=brand,
            brand_dir=brand_dir,
            seed_paths=all_seed_paths,
            output_dir=output_dir,
            api_key=api_key,
            already_generated=already_generated,
            manifest=manifest,
            manifest_path=manifest_path,
            log_path=log_path,
            run_timestamp=run_timestamp,
        )
        for entry in entries:
            run_total_cost += entry["cost_usd"]

    # --- Summary ---
    n_generated = len(manifest.get("generated", []))
    mode_label = "turnaround" if "character_sheet" in brand else "multi-angle"
    print(f"\nDone ({mode_label}). {n_generated} ref(s) in manifest.")
    print(
        f"Run cost: ${run_total_cost:.2f} | "
        f"Total in manifest: ${manifest.get('total_cost_usd', 0):.2f}"
    )
    if failures:
        print(f"\nFAILURES ({len(failures)}):", file=sys.stderr)
        for f in failures:
            print(f"  slug={f['slug']}", file=sys.stderr)
            print(f"  error={f['error']}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
