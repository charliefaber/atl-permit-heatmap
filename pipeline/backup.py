"""Copy data/raw to BACKUP_DIR (from .env) and verify every manifested file's SHA-256 there.

Only adds or updates files; never deletes anything at the destination.
"""
import shutil
import sys
from pathlib import Path

from pipeline.config import ROOT, load_config
from pipeline.rawstore import read_manifest, sha256_file


def main() -> int:
    cfg = load_config()
    if not cfg.get("backup_dir"):
        print("BACKUP_DIR is not set in .env (e.g. an external drive or a synced cloud folder).")
        return 1
    src = ROOT / "data" / "raw"
    dst = Path(cfg["backup_dir"]) / "raw"
    copied = 0
    for f in src.rglob("*"):
        if f.is_file() and not f.name.endswith(".part"):
            t = dst / f.relative_to(src)
            s = f.stat()
            if not t.exists() or t.stat().st_size != s.st_size or t.stat().st_mtime < s.st_mtime:
                t.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, t)
                copied += 1
    bad = checked = 0
    for manifest in src.rglob("MANIFEST.sha256"):
        rel_dir = manifest.parent.relative_to(src)
        for rel, digest in read_manifest(manifest).items():
            checked += 1
            target = dst / rel_dir / rel
            if not target.exists() or sha256_file(target) != digest:
                bad += 1
                print(f"MISMATCH {rel_dir / rel}")
    print(f"copied {copied} files to {dst}; verified {checked - bad}/{checked} checksums")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
