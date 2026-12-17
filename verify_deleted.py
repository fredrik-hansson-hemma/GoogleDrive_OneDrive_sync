#!/usr/bin/env python3
"""
Verify that files marked as deleted in the checklist still exist on OneDrive.

Run this after deleting files from Google Photos to confirm nothing was lost
before the 60-day trash window closes.

Usage:
  python3 verify_deleted.py --onedrive onedrive_fredrik: \
      --onedrive onedrive_ziggy: --onedrive onedrive_zelda:
"""

import argparse
import json
import subprocess
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

CHECKLIST_DEFAULT = Path(__file__).parent / "deletion_priority_checklista.txt"
MEDIA_EXTENSIONS = {
    ".mp4", ".mov", ".avi", ".mkv", ".m4v", ".wmv", ".flv", ".webm",
    ".3gp", ".mts", ".m2ts", ".jpg", ".jpeg", ".png", ".gif",
    ".heic", ".heif", ".raw", ".cr2", ".nef", ".arw", ".dng",
}


def parse_deleted_files(path: Path) -> list[dict]:
    """Return all X-marked individual file entries from the checklist."""
    entries = []
    in_section = False
    for line in path.read_text("utf-8").splitlines():
        if "## Topp" in line and "enskilda filer" in line:
            in_section = True
            continue
        if line.startswith("## ") and in_section:
            break
        if not in_section or not line or line.startswith("-") or "Storlek" in line:
            continue
        if not line.startswith("X"):
            continue

        raw = line[1:]
        if len(raw) < 52:
            continue
        size_str = raw[0:10].strip()
        album = raw[12:50].strip()
        filename = raw[52:].strip()
        if not filename or Path(filename).suffix.lower() not in MEDIA_EXTENSIONS:
            continue
        entries.append(dict(size_str=size_str, album=album, filename=filename))
    return entries


def build_index(remotes: list[str]) -> dict[str, list[str]]:
    """Scan OneDrive remotes. Returns {filename.lower() → [path, ...]}."""
    index: dict[str, list] = defaultdict(list)
    for remote in remotes:
        print(f"  Scanning {remote} ...", end=" ", flush=True)
        result = subprocess.run(
            ["rclone", "lsjson", "--recursive", remote],
            capture_output=True, text=True,
        )
        stdout = result.stdout.strip()
        if not stdout:
            print(f"(tomt eller fel)")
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
                index[item["Name"].lower()].append(item["Path"])
                count += 1
        print(f"{count:,} filer")
    return dict(index)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verifiera att X-markerade filer i checklistfilen finns på OneDrive.",
    )
    parser.add_argument(
        "--checklist", default=str(CHECKLIST_DEFAULT),
        help="Sökväg till checklistfilen",
    )
    parser.add_argument(
        "--onedrive", metavar="REMOTE", action="append", default=[],
        required=True,
        help="OneDrive-remote att söka i (kan upprepas)",
    )
    args = parser.parse_args()

    path = Path(args.checklist)
    if not path.exists():
        print(f"Fel: checklistfilen hittades inte: {path}", file=sys.stderr)
        return 1

    deleted = parse_deleted_files(path)
    if not deleted:
        print("Inga X-markerade filer hittades i checklistfilen.")
        return 0

    print(f"Hittade {len(deleted)} raderade filer i checklistfilen.\n")
    print("Bygger OneDrive-index...")
    index = build_index(args.onedrive)
    print()

    found, missing = [], []
    for entry in deleted:
        hits = index.get(entry["filename"].lower(), [])
        if hits:
            found.append((entry, hits[0]))
        else:
            missing.append(entry)

    W = 62
    print("═" * W)
    if not missing:
        print(f"✓ VERIFIERAT: Alla {len(found)} raderade filer finns på OneDrive.")
        print(f"  Säkert att låta Google Photos-papperskorgen tömmas.")
    else:
        print(f"✗ VARNING: {len(missing)} av {len(deleted)} filer SAKNAS på OneDrive!")
        print(f"  Återställ dem från Google Photos-papperskorgen snarast!")
        print()
        print(f"  Saknade filer:")
        for e in missing:
            print(f"    {e['size_str']:>10}  {e['album']}/{e['filename']}")
    print("═" * W)

    if found:
        print(f"\nBekräftade ({len(found)} filer):")
        for e, loc in found:
            print(f"  ✓  {e['filename']}")
            print(f"       → {loc}")

    # Save report
    timestamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    report_path = Path(__file__).parent / f"verify_deleted_{timestamp}.txt"
    lines = [
        f"# Verifieringsrapport för raderade filer",
        f"# Skapad: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"# Kollade remotes: {', '.join(args.onedrive)}",
        f"# Resultat: {len(found)}/{len(deleted)} filer bekräftade",
        "",
    ]
    if missing:
        lines.append("## SAKNAS på OneDrive")
        for e in missing:
            lines.append(f"  {e['size_str']:>10}  {e['album']}/{e['filename']}")
        lines.append("")
    lines.append("## Bekräftade på OneDrive")
    for e, loc in found:
        lines.append(f"  {e['filename']} → {loc}")
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nRapport sparad: {report_path}")

    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
