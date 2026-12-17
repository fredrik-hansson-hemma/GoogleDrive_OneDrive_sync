#!/usr/bin/env python3
"""
Verify that all media files in the local Google Photos Takeout exist on OneDrive.

Local Takeout = ground truth.
OneDrive      = where files were migrated to.

Files in Takeout but missing from OneDrive = at risk of being lost.

Usage:
  python3 verify_takeout.py \
      --takeout "/home/freha296/takeout_extracted/Takeout/Google Photos" \
      --onedrive onedrive_fredrik: \
      --onedrive onedrive_ziggy: \
      --onedrive onedrive_zelda:
"""

import argparse
import json
import subprocess
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

TAKEOUT_DEFAULT = Path("/home/freha296/takeout_extracted/Takeout/Google Photos")

MEDIA_EXTENSIONS = {
    ".mp4", ".mov", ".avi", ".mkv", ".m4v", ".wmv", ".flv", ".webm",
    ".3gp", ".mts", ".m2ts", ".jpg", ".jpeg", ".png", ".gif",
    ".heic", ".heif", ".raw", ".cr2", ".nef", ".arw", ".dng",
}


def scan_takeout(root: Path) -> dict[str, tuple[str, int]]:
    """
    Scan local Takeout folder.
    Returns {filename.lower(): (original_filename, size_bytes)}.
    Duplicate filenames (same name in multiple albums): kept, last seen wins —
    we care about existence, not path.
    """
    print(f"  Skannar {root} ...", end=" ", flush=True)
    files: dict[str, tuple[str, int]] = {}
    for f in root.rglob("*"):
        if not f.is_file():
            continue
        if f.suffix.lower() not in MEDIA_EXTENSIONS:
            continue
        files[f.name.lower()] = (f.name, f.stat().st_size)
    print(f"{len(files):,} mediafiler")
    return files


def scan_onedrive(remotes: list[str]) -> dict[str, list[tuple[str, int]]]:
    """
    Scan OneDrive remotes.
    Returns {filename.lower(): [(path, size), ...]}.
    """
    index: dict[str, list] = defaultdict(list)
    for remote in remotes:
        print(f"  Skannar {remote} ...", end=" ", flush=True)
        result = subprocess.run(
            ["rclone", "lsjson", "--recursive", remote],
            capture_output=True, text=True,
        )
        stdout = result.stdout.strip()
        if not stdout:
            print("(tomt eller fel)")
            continue
        try:
            items = json.loads(stdout)
        except json.JSONDecodeError:
            last = stdout.rfind("}")
            try:
                items = json.loads(stdout[:last + 1] + "\n]")
            except json.JSONDecodeError:
                items = []
        count = 0
        for item in items:
            if not item.get("IsDir"):
                index[item["Name"].lower()].append(
                    (item["Path"], item.get("Size", 0))
                )
                count += 1
        print(f"{count:,} filer")
    return dict(index)


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verifiera att Takeout-filer finns på OneDrive.",
    )
    parser.add_argument(
        "--takeout", default=str(TAKEOUT_DEFAULT),
        help="Sökväg till lokal Takeout-mapp",
    )
    parser.add_argument(
        "--onedrive", metavar="REMOTE", action="append", default=[],
        required=True,
        help="OneDrive-remote att söka i (kan upprepas)",
    )
    args = parser.parse_args()

    takeout_root = Path(args.takeout)
    if not takeout_root.exists():
        print(f"Fel: Takeout-mappen hittades inte: {takeout_root}", file=sys.stderr)
        return 1

    print("Skannar källfiler...")
    takeout = scan_takeout(takeout_root)

    print("\nSkannar OneDrive (kan ta några minuter)...")
    onedrive = scan_onedrive(args.onedrive)

    print("\nJämför...")
    missing, found = [], []
    for name_lower, (orig_name, size) in takeout.items():
        if name_lower in onedrive:
            found.append((orig_name, size, onedrive[name_lower][0][0]))
        else:
            missing.append((orig_name, size))

    missing_size = sum(s for _, s in missing)
    total_size = sum(s for _, s in takeout.values())

    W = 62
    print()
    print("═" * W)
    if not missing:
        print(f"✓ VERIFIERAT: Alla {len(found):,} Takeout-filer finns på OneDrive.")
        print(f"  Inget har försvunnit. Papperskorgen kan tömmas utan risk.")
    else:
        print(f"✗ VARNING: {len(missing):,} av {len(takeout):,} filer saknas på OneDrive")
        print(f"  ({human_size(missing_size)} av totalt {human_size(total_size)})")
        print()

        # Group by album (subfolder)
        by_album: dict[str, list] = defaultdict(list)
        for orig_name, size in missing:
            # Find which album this file belongs to by searching Takeout
            hit = next(
                (str(f.parent.name) for f in takeout_root.rglob(orig_name)),
                "okänt album",
            )
            by_album[hit].append((orig_name, size))

        album_rows = sorted(
            ((album, files, sum(s for _, s in files))
             for album, files in by_album.items()),
            key=lambda x: x[2], reverse=True,
        )
        print("Saknade filer per album:")
        col = max(len(a) for a, _, _ in album_rows)
        for album, files, size in album_rows:
            print(f"  {album:{col}}  {len(files):>5} filer  {human_size(size):>10}")

        print()
        print(f"Saknade filer (topp {min(20, len(missing))} störst):")
        for orig_name, size in sorted(missing, key=lambda x: x[1], reverse=True)[:20]:
            print(f"  {human_size(size):>10}  {orig_name}")
        if len(missing) > 20:
            print(f"  ... och {len(missing) - 20} till (se rapporten)")
    print("═" * W)

    # Save report
    timestamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    report_path = Path(__file__).parent / f"verify_takeout_{timestamp}.txt"
    lines = [
        "# Verifieringsrapport: Takeout vs OneDrive",
        f"# Skapad: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"# Takeout: {args.takeout}",
        f"# OneDrive: {', '.join(args.onedrive)}",
        f"# Resultat: {len(found):,}/{len(takeout):,} filer bekräftade",
        "",
    ]
    if missing:
        lines += [
            f"## SAKNAS på OneDrive ({len(missing):,} filer, {human_size(missing_size)})",
            f"{'Storlek':>10}  Filnamn",
            "-" * 60,
        ]
        for orig_name, size in sorted(missing, key=lambda x: x[1], reverse=True):
            lines.append(f"{human_size(size):>10}  {orig_name}")
        lines.append("")

    lines += [
        f"## Bekräftade på OneDrive ({len(found):,} filer)",
        f"{'Storlek':>10}  Filnamn  →  OneDrive-sökväg",
        "-" * 60,
    ]
    for orig_name, size, loc in sorted(found, key=lambda x: x[1], reverse=True):
        lines.append(f"{human_size(size):>10}  {orig_name}  →  {loc}")

    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nFullständig rapport: {report_path}")

    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
