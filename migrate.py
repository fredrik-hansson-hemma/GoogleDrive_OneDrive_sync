#!/usr/bin/env python3
"""
Migrate media files from Google Drive to OneDrive, skipping duplicates.

Requires rclone to be installed and configured with named remotes.
Run with --help for usage, or --setup-guide for rclone setup instructions.
"""

import argparse
import json
import subprocess
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from dataclasses import dataclass
from typing import Optional

PHOTO_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tiff", ".tif", ".webp",
    ".heic", ".heif", ".raw", ".cr2", ".nef", ".arw", ".dng", ".orf",
}
VIDEO_EXTS = {
    ".mp4", ".mov", ".avi", ".mkv", ".m4v", ".wmv", ".flv", ".webm",
    ".3gp", ".mts", ".m2ts", ".ts", ".vob",
}
MEDIA_EXTENSIONS = PHOTO_EXTS | VIDEO_EXTS

SETUP_GUIDE = """
SETUP GUIDE — Configure rclone for Google Drive and OneDrive
=============================================================

1. Install rclone:
   curl https://rclone.org/install.sh | sudo bash

2. Configure Google Drive:
   rclone config
   → n (new remote) → name: gdrive → Google Drive → follow OAuth prompts

3. Configure each OneDrive account:
   rclone config
   → n (new remote) → name: onedrive1 → Microsoft OneDrive → follow prompts
   Repeat for onedrive2, onedrive3 (or however many you have)

4. Verify your remotes:
   rclone listremotes

5. Test access:
   rclone lsd gdrive:
   rclone lsd onedrive1:

Then run this script:
   python3 migrate.py --gdrive gdrive: --onedrive onedrive1: \\
       --check-also onedrive2: --check-also onedrive3: --dry-run
"""


@dataclass
class FileInfo:
    path: str       # relative path within the remote
    size: int
    md5: Optional[str] = None


def rclone(*args, capture=True, check=True) -> subprocess.CompletedProcess:
    cmd = ["rclone"] + [str(a) for a in args]
    return subprocess.run(cmd, capture_output=capture, text=True, check=check)


def list_media_files(remote: str, use_checksums: bool) -> dict[str, FileInfo]:
    """Return dict[relative_path → FileInfo] for all media files under `remote`."""
    args = ["lsjson", "--recursive", remote]
    if use_checksums:
        args.append("--hash")

    result = rclone(*args, check=False)

    stdout = result.stdout.strip()
    if not stdout:
        if result.returncode != 0:
            stderr_lower = result.stderr.lower()
            if "directory not found" in stderr_lower or "object not found" in stderr_lower:
                return {}
            raise subprocess.CalledProcessError(
                result.returncode, result.args, result.stdout, result.stderr
            )
        return {}

    if result.returncode != 0:
        # Partial listing (e.g. OneDrive Personal Vault requires extra auth) — warn and continue.
        print(f"\n  [warn] rclone exited with errors for {remote} — using partial results.")
        if result.stderr.strip():
            for line in result.stderr.strip().splitlines()[-3:]:
                print(f"         {line}")

    try:
        items = json.loads(stdout)
    except json.JSONDecodeError:
        # rclone may truncate JSON mid-stream when an error interrupts the listing
        # (e.g. OneDrive Personal Vault). Recover by closing the array after the
        # last complete object.
        last_close = stdout.rfind('}')
        if last_close == -1:
            items = []
        else:
            try:
                items = json.loads(stdout[:last_close + 1] + '\n]')
                print(f"  [warn] JSON was truncated; recovered {len(items)} items.")
            except json.JSONDecodeError:
                items = []

    files: dict[str, FileInfo] = {}

    for item in items:
        if item.get("IsDir"):
            continue
        ext = Path(item["Name"]).suffix.lower()
        if ext not in MEDIA_EXTENSIONS:
            continue

        md5 = None
        if use_checksums:
            hashes = item.get("Hashes", {})
            md5 = hashes.get("MD5") or hashes.get("SHA-1") or hashes.get("SHA1")

        files[item["Path"]] = FileInfo(
            path=item["Path"],
            size=item["Size"],
            md5=md5,
        )

    return files


def build_onedrive_index(
    onedrive_remotes: list[str], use_checksums: bool
) -> tuple[set[tuple[str, str, int]], set[tuple[str, int]]]:
    """
    Scan all OneDrive remotes and return:
      - known_checksum_triples: set of (md5, lowercase_name, size) tuples
      - known_name_size: set of (lowercase_name, size) tuples
    """
    known_checksum_triples: set[tuple[str, str, int]] = set()
    known_name_size: set[tuple[str, int]] = set()

    for remote in onedrive_remotes:
        print(f"  Scanning {remote} ...", end=" ", flush=True)
        files = list_media_files(remote, use_checksums)
        print(f"{len(files)} media files")
        for info in files.values():
            name = Path(info.path).name.lower()
            if info.md5:
                known_checksum_triples.add((info.md5, name, info.size))
            known_name_size.add((name, info.size))

    return known_checksum_triples, known_name_size


def is_duplicate(
    info: FileInfo,
    known_checksum_triples: set[tuple[str, str, int]],
    known_name_size: set[tuple[str, int]],
    use_checksums: bool,
) -> bool:
    name = Path(info.path).name.lower()
    if use_checksums:
        if info.md5:
            # All three must match: checksum, name, and size.
            return (info.md5, name, info.size) in known_checksum_triples
        # Hash unavailable for this file — fall back to name+size.
    return (name, info.size) in known_name_size


def copy_files(
    gdrive_remote: str,
    onedrive_target: str,
    paths: list[str],
    dry_run: bool,
) -> None:
    files_from = Path("/tmp/rclone_migrate_files.txt")
    files_from.write_text("\n".join(sorted(paths)))

    cmd = [
        "copy", gdrive_remote, onedrive_target,
        "--files-from", str(files_from),
        "--progress",
        "--transfers", "4",
        "--retries", "3",
    ]
    if dry_run:
        cmd.append("--dry-run")

    rclone(*cmd, capture=False)


def delete_files(gdrive_remote: str, paths: list[str]) -> None:
    files_from = Path("/tmp/rclone_delete_files.txt")
    files_from.write_text("\n".join(sorted(paths)))

    rclone("delete", gdrive_remote, "--files-from", str(files_from),
           "--progress", capture=False)


def human_size(total_bytes: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if total_bytes < 1024:
            return f"{total_bytes:.1f} {unit}"
        total_bytes /= 1024
    return f"{total_bytes:.1f} PB"


SCRIPT_DIR = Path(__file__).parent


def verify_migration(
    copied_paths: list[str],
    source_files: dict[str, FileInfo],
    onedrive_target: str,
) -> tuple[list[str], list[str]]:
    """Scan onedrive_target and return (verified_paths, missing_paths)."""
    print(f"  Scanning {onedrive_target} for copied files...", flush=True)
    target_files = list_media_files(onedrive_target, use_checksums=False)
    target_ns: set[tuple[str, int]] = {
        (Path(p).name.lower(), info.size) for p, info in target_files.items()
    }
    verified, missing = [], []
    for path in copied_paths:
        info = source_files[path]
        if (Path(path).name.lower(), info.size) in target_ns:
            verified.append(path)
        else:
            missing.append(path)
    return verified, missing


def generate_deletion_list(
    source_files: dict[str, FileInfo],
    output_path: Path,
    top_n: int = 30,
) -> None:
    """Write a Google Photos deletion priority list (largest files/albums first)."""
    # De-duplicate: the same photo can appear in multiple Takeout album folders.
    seen: dict[tuple[str, int], str] = {}
    for path in sorted(source_files):
        key = (Path(path).name.lower(), source_files[path].size)
        if key not in seen:
            seen[key] = path

    # Group unique photos by album (top-level folder in the Takeout tree).
    album_files: dict[str, list[FileInfo]] = defaultdict(list)
    for path in seen.values():
        info = source_files[path]
        album = str(Path(path).parts[0]) if len(Path(path).parts) > 1 else "."
        album_files[album].append(info)

    album_stats = sorted(
        ((album, files, sum(f.size for f in files)) for album, files in album_files.items()),
        key=lambda x: x[2], reverse=True,
    )
    top_individual = sorted(
        (
            (source_files[p], str(Path(p).parts[0]) if len(Path(p).parts) > 1 else ".")
            for p in seen.values()
        ),
        key=lambda x: x[0].size, reverse=True,
    )

    W = 92
    lines = [
        "# Google Photos — raderingslista sorterad efter storlek",
        f"# Skapad: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "# Radera uppifrån och ned — varje rad frisar mest utrymme per åtgärd.",
        "",
        f"## Topp {top_n} enskilda filer (störst först)",
        f"{'Storlek':>10}  {'Album':<38}  Filnamn",
        "-" * W,
    ]
    for info, album in top_individual[:top_n]:
        lines.append(
            f"{human_size(info.size):>10}  {album[:38]:<38}  {Path(info.path).name}"
        )
    lines += [
        "",
        "## Album sorterade efter total storlek",
        f"{'Total':>10}  {'Filer':>6}  {'Största fil':>12}  Album",
        "-" * W,
    ]
    for album, files, total in album_stats:
        largest = max(files, key=lambda f: f.size)
        lines.append(
            f"{human_size(total):>10}  {len(files):>6,}  {human_size(largest.size):>12}  {album}"
        )
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _folder_stats(
    unique: list[str], duplicates: list[str], files: dict[str, FileInfo], top_n: int = 12
) -> list[tuple[str, int, int, int]]:
    """(folder, unique_count, dup_count, unique_bytes) sorted by unique_bytes desc."""
    u_count: dict[str, int] = defaultdict(int)
    d_count: dict[str, int] = defaultdict(int)
    u_bytes: dict[str, int] = defaultdict(int)
    for p in unique:
        folder = Path(p).parts[0] if len(Path(p).parts) > 1 else "."
        u_count[folder] += 1
        u_bytes[folder] += files[p].size
    for p in duplicates:
        folder = Path(p).parts[0] if len(Path(p).parts) > 1 else "."
        d_count[folder] += 1
    folders = set(u_count) | set(d_count)
    rows = [(f, u_count[f], d_count[f], u_bytes[f]) for f in folders]
    rows.sort(key=lambda x: x[3], reverse=True)
    return rows[:top_n]


def _type_stats(
    paths: list[str], files: dict[str, FileInfo]
) -> list[tuple[str, set[str], int, int]]:
    """(category, exts_seen, count, total_bytes) for photos and videos."""
    photo_count = photo_bytes = 0
    video_count = video_bytes = 0
    photo_exts: set[str] = set()
    video_exts: set[str] = set()
    for p in paths:
        ext = Path(p).suffix.lower()
        size = files[p].size
        if ext in PHOTO_EXTS:
            photo_count += 1
            photo_bytes += size
            photo_exts.add(ext)
        elif ext in VIDEO_EXTS:
            video_count += 1
            video_bytes += size
            video_exts.add(ext)
    result = []
    if photo_count:
        result.append(("Photo", photo_exts, photo_count, photo_bytes))
    if video_count:
        result.append(("Video", video_exts, video_count, video_bytes))
    return result


def _build_command(args: argparse.Namespace) -> str:
    parts = ["python3 migrate.py"]
    if args.gdrive != "gdrive:":
        parts.append(f"--gdrive {args.gdrive}")
    if args.gdrive_path:
        parts.append(f"--gdrive-path {args.gdrive_path}")
    parts.append(f"--onedrive {args.onedrive}")
    if args.onedrive_path != "GDrive_migration":
        parts.append(f"--onedrive-path {args.onedrive_path}")
    for r in args.check_also:
        parts.append(f"--check-also {r}")
    if args.checksums:
        parts.append("--checksums")
    if args.delete_after:
        parts.append("--delete-after")
    return " ".join(parts)


def _verify_only_report(
    missing: list[str],
    verified: list[str],
    gdrive_files: dict[str, FileInfo],
    check_remotes: list[str],
) -> int:
    """Print a verification report and save it to disk. Returns exit code."""
    total = len(missing) + len(verified)
    missing_size = sum(gdrive_files[p].size for p in missing)

    W = 62
    sep = "═" * W

    if not missing:
        print(sep)
        print("✓ VERIFIERAT: Alla {:,} filer finns på OneDrive.".format(total))
        print("  Säkert att låta Google Photos-papperskorgen tömmas.")
        print(sep)
        _save_verification_report(missing, verified, gdrive_files, check_remotes)
        return 0

    print(sep)
    print("✗ VARNING: {:,} av {:,} filer saknas på OneDrive ({})".format(
        len(missing), total, human_size(missing_size)))
    print("  Dessa kan försvinna permanent när Google Photos-papperskorgen töms.")
    print("  Återställ dem från papperskorgen (du har 60 dagar från raderingen).")
    print(sep)

    # Group missing files by top-level folder (album)
    folder_missing: dict[str, list[str]] = defaultdict(list)
    for p in missing:
        folder = Path(p).parts[0] if len(Path(p).parts) > 1 else "."
        folder_missing[folder].append(p)

    folder_rows = sorted(
        ((folder, paths, sum(gdrive_files[p].size for p in paths))
         for folder, paths in folder_missing.items()),
        key=lambda x: x[2], reverse=True,
    )

    print("\nSaknade filer per album:")
    col = max((len(r[0]) for r in folder_rows), default=6)
    print(f"  {'Album':{col}}  {'Filer':>6}  Storlek")
    for folder, paths, size in folder_rows:
        print(f"  {folder:{col}}  {len(paths):>6,}  {human_size(size)}")

    top_missing = sorted(missing, key=lambda p: gdrive_files[p].size, reverse=True)
    print(f"\nSaknade filer (topp {min(10, len(top_missing))} störst):")
    for p in top_missing[:10]:
        print(f"  {human_size(gdrive_files[p].size):>10}  {p}")
    if len(top_missing) > 10:
        print(f"  ... och {len(top_missing) - 10} till (se rapporten)")

    report_path = _save_verification_report(missing, verified, gdrive_files, check_remotes)
    print(f"\nFullständig rapport sparad: {report_path}")
    print(sep)
    return 1


def _save_verification_report(
    missing: list[str],
    verified: list[str],
    gdrive_files: dict[str, FileInfo],
    check_remotes: list[str],
) -> Path:
    """Write a detailed verification report to disk and return its path."""
    timestamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    report_path = SCRIPT_DIR / f"verification_report_{timestamp}.txt"
    total = len(missing) + len(verified)
    lines = [
        f"# OneDrive-verifieringsrapport",
        f"# Skapad: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"# Kollade remotes: {', '.join(check_remotes)}",
        f"#",
        f"# Resultat: {len(verified):,}/{total:,} filer bekräftade på OneDrive",
    ]
    if not missing:
        lines += ["# STATUS: OK — alla filer finns på OneDrive", ""]
    else:
        missing_size = sum(gdrive_files[p].size for p in missing)
        lines += [
            f"# STATUS: VARNING — {len(missing):,} filer saknas ({human_size(missing_size)})",
            "",
            "## Saknade filer (sorterade efter storlek)",
            f"{'Storlek':>10}  Sökväg",
            "-" * 80,
        ]
        for p in sorted(missing, key=lambda x: gdrive_files[x].size, reverse=True):
            lines.append(f"{human_size(gdrive_files[p].size):>10}  {p}")
        lines += [
            "",
            "## Bekräftade filer",
            f"{'Storlek':>10}  Sökväg",
            "-" * 80,
        ]
        for p in sorted(verified, key=lambda x: gdrive_files[x].size, reverse=True):
            lines.append(f"{human_size(gdrive_files[p].size):>10}  {p}")

    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report_path


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Migrate Google Drive media to OneDrive, skipping duplicates.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--setup-guide", action="store_true",
                        help="Print rclone setup instructions and exit")
    parser.add_argument("--gdrive", default="gdrive:",
                        help="rclone remote for Google Drive root (default: gdrive:)")
    parser.add_argument("--gdrive-path", default="",
                        help="Subfolder on Google Drive, e.g. 'Photos'")
    parser.add_argument("--onedrive", required=False,
                        help="Target OneDrive remote, e.g. 'onedrive1:'")
    parser.add_argument("--onedrive-path", default="GDrive_migration",
                        help="Target folder on OneDrive (default: GDrive_migration)")
    parser.add_argument("--check-also", metavar="REMOTE", action="append", default=[],
                        help="Additional OneDrive remotes to check for duplicates "
                             "(can be repeated, e.g. --check-also onedrive2: --check-also onedrive3:)")
    parser.add_argument("--checksums", action="store_true",
                        help="Use MD5/SHA-1 checksums for deduplication "
                             "(slower but catches duplicates with different names)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would happen without copying or deleting anything")
    parser.add_argument("--delete-after", action="store_true",
                        help="Delete files from Google Drive after successful copy")
    parser.add_argument("--verify-only", action="store_true",
                        help="Verify that all Google Drive files exist on OneDrive — "
                             "no copying. Run this after deleting from Google Photos to "
                             "confirm everything is safely backed up before the "
                             "60-day trash window closes.")
    args = parser.parse_args()

    if args.setup_guide:
        print(SETUP_GUIDE)
        return 0

    if not args.onedrive and not args.verify_only:
        parser.error("--onedrive is required (e.g. --onedrive onedrive1:)")
    if args.verify_only and not args.onedrive and not args.check_also:
        parser.error("--verify-only requires at least one OneDrive remote "
                     "(--onedrive or --check-also)")

    gdrive_src = args.gdrive.rstrip("/") + ("/" + args.gdrive_path if args.gdrive_path else "")
    onedrive_dst = args.onedrive.rstrip("/") + "/" + args.onedrive_path.strip("/")

    # All OneDrive remotes to check for duplicates (target + extras)
    all_onedrive_remotes = [args.onedrive.rstrip("/") + ":"] if ":" not in args.onedrive else [args.onedrive]
    # Re-parse: user passes "onedrive1:" already, just collect them
    check_remotes: list[str] = [args.onedrive] + args.check_also

    if args.verify_only:
        print(f"=== Google Drive → OneDrive verifiering ===")
        print(f"Source : {gdrive_src}")
        print(f"Kollar : {', '.join(check_remotes)}")
        print(f"Metod  : {'checksum (MD5/SHA-1)' if args.checksums else 'filnamn + storlek'}")
    else:
        print(f"=== Google Drive → OneDrive migration ===")
        print(f"Source : {gdrive_src}")
        print(f"Target : {onedrive_dst}")
        print(f"Dedup  : {'checksum (MD5/SHA-1)' if args.checksums else 'filename + size'}")
        print(f"Mode   : {'DRY RUN' if args.dry_run else 'LIVE'}")
    print()

    print("Step 1: Listing media files on Google Drive...")
    gdrive_files = list_media_files(gdrive_src, args.checksums)
    gdrive_total = sum(f.size for f in gdrive_files.values())
    print(f"  {len(gdrive_files)} media files ({human_size(gdrive_total)})\n")

    if not gdrive_files:
        print("Nothing found on Google Drive. Check your --gdrive / --gdrive-path settings.")
        return 1

    print("Step 2: Scanning OneDrive accounts for duplicates...")
    known_checksum_triples, known_name_size = build_onedrive_index(check_remotes, args.checksums)
    print()

    print("Step 3: Identifying unique files...")
    unique: list[str] = []
    duplicates: list[str] = []

    for path, info in gdrive_files.items():
        if is_duplicate(info, known_checksum_triples, known_name_size, args.checksums):
            duplicates.append(path)
        else:
            unique.append(path)

    total_count = len(gdrive_files)
    unique_size = sum(gdrive_files[p].size for p in unique)
    dup_pct = 100 * len(duplicates) / total_count if total_count else 0
    unique_pct = 100 * len(unique) / total_count if total_count else 0

    print(f"  {len(duplicates):>6,} duplicates ({dup_pct:.0f}%)  — already on OneDrive, will skip")
    print(f"  {len(unique):>6,} to copy     ({unique_pct:.0f}%)  — {human_size(unique_size)}")
    print()

    if args.verify_only:
        return _verify_only_report(unique, duplicates, gdrive_files, check_remotes)

    if not unique:
        print("All files are already on OneDrive. Nothing to do!")
        return 0

    if args.dry_run:
        if dup_pct > 95:
            print(f"  [warn] {dup_pct:.0f}% duplicates is very high — verify your OneDrive remote is correct.\n")
        elif dup_pct == 0 and known_name_size:
            print(f"  [warn] 0% duplicates despite OneDrive having files — dedup may not be working as expected.\n")

        folder_rows = _folder_stats(unique, duplicates, gdrive_files)
        if folder_rows:
            shown = sum(r[1] + r[2] for r in folder_rows)
            label = (f"top {len(folder_rows)} folders by size to copy"
                     if shown < total_count else "sorted by size to copy")
            print(f"Per-folder breakdown ({label}):")
            col = max((len(r[0]) for r in folder_rows), default=6)
            col = max(col, 6)
            print(f"  {'Folder':{col}}  {'To copy':>8}  {'Skip':>6}  Size")
            for folder, u, d, ub in folder_rows:
                print(f"  {folder:{col}}  {u:>8,}  {d:>6,}  {human_size(ub)}")
            if shown < total_count:
                print(f"  ... and {total_count - shown} files in other folders not shown")

        type_rows = _type_stats(unique, gdrive_files)
        if type_rows:
            print("\nBy type (files to copy):")
            for cat, exts, count, size in type_rows:
                ext_str = " ".join(sorted(exts)[:5])
                if len(exts) > 5:
                    ext_str += " ..."
                print(f"  {cat:5} ({ext_str})  {count:,} files  {human_size(size)}")

        deletion_path = SCRIPT_DIR / "deletion_priority.txt"
        print(f"\nStep 4 (preview): Generating deletion priority list...")
        generate_deletion_list(gdrive_files, deletion_path)
        print(f"  Saved to: {deletion_path}")
        print(f"  (Contains all {len(gdrive_files):,} source files — safe to delete from")
        print(f"   Google Photos once migration is verified.)\n")

        print(f"Re-run without --dry-run to copy:")
        print(f"  {_build_command(args)}")
        return 0

    print(f"Step 4: Copying {len(unique):,} files to {onedrive_dst} ...")
    copy_files(gdrive_src, onedrive_dst, unique, dry_run=False)
    print("  Copy complete.\n")

    print(f"Step 5: Verifying {len(unique):,} files on {onedrive_dst} ...")
    verified, missing = verify_migration(unique, gdrive_files, onedrive_dst)
    print(f"  {len(verified):,} filer bekräftade på OneDrive ✓")
    if missing:
        print(f"  VARNING: {len(missing):,} filer hittades INTE på OneDrive:")
        for p in sorted(missing)[:10]:
            print(f"    {p}")
        if len(missing) > 10:
            print(f"    ... och {len(missing) - 10} till")
        print("  Radera INTE från Google Photos förrän alla filer är verifierade.")
    else:
        deletion_path = SCRIPT_DIR / "deletion_priority.txt"
        print(f"\nStep 6: Sparar raderingslista för Google Photos...")
        generate_deletion_list(gdrive_files, deletion_path)
        print(f"  Sparad: {deletion_path}")
        print(f"  Alla filer finns nu på OneDrive. Du kan radera från Google Photos")
        print(f"  med listan som guide — börja uppifrån för att fria mest utrymme.\n")

    if args.delete_after:
        print(f"Step 5: Deleting {len(unique)} files from Google Drive...")
        confirm = input("  Type 'yes' to confirm deletion from Google Drive: ").strip().lower()
        if confirm == "yes":
            delete_files(gdrive_src, unique)
            print("  Deletion complete.")
        else:
            print("  Deletion cancelled.")

    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
