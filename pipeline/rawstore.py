"""Write-once raw storage: atomic writes, never overwrite, SHA-256 manifest."""
import gzip
import hashlib
import os
from pathlib import Path


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_once(path: Path, data: bytes, manifest: Path, gz: bool = True) -> str:
    """Write data to path (gzipped if gz), append its hash to manifest, return the hash.

    Refuses to replace an existing file: raw archives are never overwritten.
    """
    if path.exists():
        raise FileExistsError(f"refusing to overwrite raw file {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    with open(tmp, "wb") as f:
        f.write(gzip.compress(data, compresslevel=6, mtime=0) if gz else data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    digest = sha256_file(path)
    rel = path.relative_to(manifest.parent).as_posix()
    with open(manifest, "a", encoding="utf-8") as m:
        m.write(f"{digest}  {rel}\n")
    return digest


def read_manifest(manifest: Path) -> dict[str, str]:
    """relative path -> hash (last entry wins)."""
    out = {}
    if manifest.exists():
        for line in manifest.read_text(encoding="utf-8").splitlines():
            if line.strip():
                digest, rel = line.split("  ", 1)
                out[rel] = digest
    return out
