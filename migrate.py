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
from pathlib import Path
from dataclasses import dataclass
from typing import Optional

MEDIA_EXTENSIONS = {
    # Photos
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tiff", ".tif", ".webp",
    ".heic", ".heif", ".raw", ".cr2", ".nef", ".arw", ".dng", ".orf",
    # Videos
    ".mp4", ".mov", ".avi", ".mkv", ".m4v", ".wmv", ".flv", ".webm",
    ".3gp", ".mts", ".m2ts", ".ts", ".vob",
}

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

    try:
        result = rclone(*args)
    except subprocess.CalledProcessError as e:
        # Remote path may not exist yet (e.g. fresh OneDrive account)
        if "directory not found" in e.stderr.lower() or "object not found" in e.stderr.lower():
            return {}
        raise

    items = json.loads(result.stdout)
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
    args = parser.parse_args()

    if args.setup_guide:
        print(SETUP_GUIDE)
        return 0

    if not args.onedrive:
        parser.error("--onedrive is required (e.g. --onedrive onedrive1:)")

    gdrive_src = args.gdrive.rstrip("/") + ("/" + args.gdrive_path if args.gdrive_path else "")
    onedrive_dst = args.onedrive.rstrip("/") + "/" + args.onedrive_path.strip("/")

    # All OneDrive remotes to check for duplicates (target + extras)
    all_onedrive_remotes = [args.onedrive.rstrip("/") + ":"] if ":" not in args.onedrive else [args.onedrive]
    # Re-parse: user passes "onedrive1:" already, just collect them
    check_remotes: list[str] = [args.onedrive] + args.check_also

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

    unique_size = sum(gdrive_files[p].size for p in unique)

    print(f"  {len(duplicates):>6} duplicates  — already on OneDrive, will skip")
    print(f"  {len(unique):>6} unique files — {human_size(unique_size)} to copy")
    print()

    if not unique:
        print("All files are already on OneDrive. Nothing to do!")
        return 0

    if args.dry_run:
        print("DRY RUN — showing first 30 files that would be copied:")
        for p in sorted(unique)[:30]:
            print(f"  {p}")
        if len(unique) > 30:
            print(f"  ... and {len(unique) - 30} more")
        print("\nRe-run without --dry-run to perform the actual copy.")
        return 0

    print(f"Step 4: Copying {len(unique)} files to {onedrive_dst} ...")
    copy_files(gdrive_src, onedrive_dst, unique, dry_run=False)
    print("  Copy complete.\n")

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
