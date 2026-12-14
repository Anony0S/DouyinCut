"""Prepare signed Windows file updates and installer checksums for GitHub Releases."""
from __future__ import annotations

import argparse
import json
import os
import stat
import hashlib
from pathlib import Path
import re


def prepare(installer: Path, spec: Path) -> Path:
    match = re.search(r"^- 版本：(\d+\.\d+\.\d+)\s*$", spec.read_text(encoding="utf-8"), re.M)
    if not match:
        raise ValueError(".trellis/spec/project/index.md does not contain a valid application version")
    filename = f"DouyinCut-{match[1]}-setup.exe"
    if installer.name != filename:
        raise ValueError(f"Installer filename must match .trellis/spec/project/index.md: {filename}")
    size = installer.stat().st_size
    if not 0 < size <= 2 * 1024**3:
        raise ValueError("Installer must be nonempty and no larger than 2 GiB")
    with installer.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    sidecar = installer.with_name(f"{filename}.sha256")
    sidecar.write_text(f"{digest}  {filename}\n", encoding="utf-8")
    return sidecar


def signing_key():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    path = Path(os.environ["DOUYINCUT_SIGNING_KEY"]).resolve(strict=True)
    if path.is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("Keep the signing key outside the repository")
    key = load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("Expected an Ed25519 PEM signing key")
    return key


def payload(tauri: Path):
    yield "douyincut.exe", tauri / "target/release/douyincut.exe"
    roots = {"frontend": tauri.parent / "dist", "runtime": tauri / "runtime/DouyinCutRuntime",
             "media": tauri / "runtime/media"}
    for prefix, root in roots.items():
        if not root.is_dir() or root.is_symlink() or root.is_junction():
            raise ValueError(f"Invalid source directory: {root}")
        for path in sorted(root.rglob("*")):
            if path.is_symlink() or path.is_junction():
                raise ValueError(f"Linked release file: {path}")
            if path.is_file():
                yield f"{prefix}/{path.relative_to(root).as_posix()}", path


def publish_files(tauri: Path, directory: Path, version: str, key):
    prefix = directory / f"DouyinCut-{version}"
    files, seen = [], set()
    with Path(f"{prefix}.pack").open("wb") as pack:
        for name, path in payload(tauri):
            if (not name.isascii() or name.lower() in seen or path.is_symlink()
                    or not stat.S_ISREG(path.stat().st_mode)
                    or any(part.endswith((" ", ".")) or "~" in part for part in name.split("/"))):
                raise ValueError(f"Unsafe release path: {name}")
            seen.add(name.lower())
            start = pack.tell()
            digest = hashlib.sha256()
            with path.open("rb") as source:
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk)
                    pack.write(chunk)
            files.append(dict(path=name, size=pack.tell()-start, sha256=digest.hexdigest()))
        if not 0 < pack.tell() < 2**31:
            raise ValueError("Invalid GitHub pack size")
    if not {"frontend/index.html", "runtime/douyincutruntime.exe", "media/ffmpeg.exe",
            "media/ffprobe.exe"} <= seen:
        raise ValueError("Incomplete Windows application")
    body = json.dumps(dict(schema=1, target="windows-x64", version=version, files=files),
                      separators=(",", ":"), sort_keys=True).encode()
    if len(body) > 8 * 1024**2:
        raise ValueError("Manifest too large")
    Path(f"{prefix}.json").write_bytes(body)
    Path(f"{prefix}.json.sig").write_bytes(key.sign(body))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--installer", type=Path)
    mode.add_argument("--public-key", action="store_true")
    mode.add_argument("--pack", type=Path)
    parser.add_argument("--expected-key", help="Public key embedded in the native build")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    spec = root / ".trellis/spec/project/index.md"
    if args.public_key:
        print(signing_key().public_key().public_bytes_raw().hex())
        return
    key = signing_key() if args.expected_key else None
    if key and key.public_key().public_bytes_raw().hex() != args.expected_key:
        raise ValueError("Signing key changed during the build")
    if args.pack:
        if not key:
            parser.error("--pack requires --expected-key")
        version = re.search(r"^- 版本：(\d+\.\d+\.\d+)\s*$", spec.read_text(encoding="utf-8"), re.M)[1]
        publish_files(root / "desktop/src-tauri", args.pack, version, key)
        return
    sidecar = prepare(args.installer, spec)
    if key:
        Path(f"{sidecar}.sig").write_bytes(key.sign(sidecar.read_bytes()))
    print(f"Release checksum: {sidecar}")


if __name__ == "__main__":
    main()
