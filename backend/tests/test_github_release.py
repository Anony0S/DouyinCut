"""Release attachments must match the single application version source."""
import hashlib
import json
import importlib.util
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
module_spec = importlib.util.spec_from_file_location("release_preparation", ROOT / "scripts/prepare-github-release.py")
release = importlib.util.module_from_spec(module_spec)
module_spec.loader.exec_module(release)


class GitHubReleaseTests(unittest.TestCase):
    def test_cli_uses_current_project_version(self):
        spec = ROOT / ".trellis/spec/project/index.md"
        version = re.search(r"^- 版本：(\d+\.\d+\.\d+)\s*$", spec.read_text(encoding="utf-8"), re.M)[1]
        with tempfile.TemporaryDirectory() as temporary:
            installer = Path(temporary) / f"DouyinCut-{version}-setup.exe"
            installer.write_bytes(b"isolated release CLI verification")
            subprocess.run([sys.executable, str(ROOT / "scripts/prepare-github-release.py"),
                            "--installer", str(installer)], check=True, capture_output=True)
            self.assertEqual(installer.with_suffix(".exe.sha256").read_text(encoding="utf-8"),
                             f"{hashlib.sha256(installer.read_bytes()).hexdigest()}  {installer.name}\n")

    def test_generates_checksum_for_exact_versioned_filename(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            spec = root / "index.md"
            spec.write_text("- 版本：0.2.137\n", encoding="utf-8")
            installer = root / "DouyinCut-0.2.137-setup.exe"
            installer.write_bytes(b"final signed installer bytes")
            checksum = release.prepare(installer, spec)
            self.assertEqual(checksum.name, installer.name + ".sha256")
            self.assertEqual(checksum.read_text(encoding="utf-8"),
                             f"{hashlib.sha256(installer.read_bytes()).hexdigest()}  {installer.name}\n")
            installer.write_bytes(b"changed after signing")
            release.prepare(installer, spec)
            self.assertIn(hashlib.sha256(installer.read_bytes()).hexdigest(), checksum.read_text())

    def test_rejects_version_mismatch_empty_package_and_missing_version(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            spec = root / "index.md"
            spec.write_text("- 版本：0.2.137\n", encoding="utf-8")
            installer = root / "DouyinCut-0.2.136-setup.exe"
            installer.write_bytes(b"installer")
            with self.assertRaises(ValueError):
                release.prepare(installer, spec)
            installer = installer.rename(root / "DouyinCut-0.2.137-setup.exe")
            installer.write_bytes(b"")
            with self.assertRaises(ValueError):
                release.prepare(installer, spec)
            spec.write_text("missing version", encoding="utf-8")
            with self.assertRaises(ValueError):
                release.prepare(installer, spec)

    def test_signed_inventory_reproduces_installed_layout(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.exceptions import InvalidSignature

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tauri = root / "src-tauri"
            sources = {
                tauri / "target/release/douyincut.exe": b"app",
                tauri / "runtime/DouyinCutRuntime/DouyinCutRuntime.exe": b"runtime",
                tauri / "runtime/media/ffmpeg.exe": b"ffmpeg",
                tauri / "runtime/media/ffprobe.exe": b"ffprobe",
                root / "dist/index.html": b"index",
                root / "dist/assets/empty.js": b"",
            }
            for path, data in sources.items():
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_bytes(data)
            key = Ed25519PrivateKey.generate()
            release.publish_files(tauri, root, "4.0.0", key)
            body = (root / "DouyinCut-4.0.0.json").read_bytes()
            signature = (root / "DouyinCut-4.0.0.json.sig").read_bytes()
            key.public_key().verify(signature, body)
            with self.assertRaises(InvalidSignature):
                key.public_key().verify(signature, body + b" ")
            paths = {}
            with (root / "DouyinCut-4.0.0.pack").open("rb") as stream:
                for entry in json.loads(body)["files"]:
                    data = stream.read(entry["size"])
                    self.assertEqual(hashlib.sha256(data).hexdigest(), entry["sha256"])
                    paths[entry["path"]] = data
                self.assertEqual(stream.read(), b"")
            self.assertEqual(paths, {
                "douyincut.exe": b"app", "runtime/DouyinCutRuntime.exe": b"runtime",
                "media/ffmpeg.exe": b"ffmpeg", "media/ffprobe.exe": b"ffprobe",
                "frontend/index.html": b"index", "frontend/assets/empty.js": b"",
            })
            (root / "dist/index.html").unlink()
            with self.assertRaises(ValueError):
                release.publish_files(tauri, root, "5.0.0", key)
