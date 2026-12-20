import json
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dsh_desktop as dd
import dsh_runtime as rt


def make_fake_runtime(
    root: Path,
    version: str = "0.3.0-rc.4",
    node_version: str = "24.24.0",
    pnpm_version: str = "11.28.5",
    *,
    platform: str | None = None,
    arch: str | None = None,
) -> dict:
    files = {
        "bin/node": (f"#!/bin/sh\necho {node_version}\n", True),
        "bin/dsh": (f"#!/bin/sh\necho {version}\n", True),
        "bin/pnpm": (f"#!/bin/sh\necho {pnpm_version}\n", True),
        "node_modules/@deepseek-ai/dsh/package.json": (
            json.dumps({"name": "@deepseek-ai/dsh", "version": version}) + "\n",
            False,
        ),
        "node_modules/@deepseek-ai/dsh/lib/bin.js": ("// fake entrypoint\n", False),
        "node_modules/pnpm/package.json": (
            json.dumps({"name": "pnpm", "version": pnpm_version}) + "\n",
            False,
        ),
    }
    entries = []
    for rel, (content, executable) in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        target.chmod(0o755 if executable else 0o644)
        entries.append(
            {
                "path": rel,
                "bytes": target.stat().st_size,
                "sha256": rt.file_sha256(target),
                "executable": executable,
            }
        )
    entries.sort(key=lambda entry: entry["path"])
    manifest = {
        "schemaVersion": 1,
        "release": {
            "version": version,
            "nodeVersion": node_version,
            "pnpmVersion": pnpm_version,
        },
        "platform": platform or rt.current_platform(),
        "arch": arch or rt.current_arch(),
        "payloadDigest": rt.payload_digest(entries),
        "sharedPackages": [
            {
                "name": "@deepseek-ai/dsh",
                "version": version,
                "path": "node_modules/@deepseek-ai/dsh",
            }
        ],
        "files": entries,
    }
    (root / rt.RUNTIME_FILE).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


class RuntimeValidationTests(unittest.TestCase):
    def test_valid_runtime_passes_full_and_fast_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "runtime"
            make_fake_runtime(root)
            ok, detail, manifest = rt.inspect_runtime(root, full=True)
            self.assertTrue(ok, detail)
            self.assertEqual(manifest["release"]["version"], "0.3.0-rc.4")

    def test_tampered_key_file_fails_fast_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "runtime"
            make_fake_runtime(root)
            original = (root / "bin/dsh").read_text(encoding="utf-8")
            (root / "bin/dsh").write_text(original.replace("echo", "evil"), encoding="utf-8")
            self.assertEqual(len(original), len((root / "bin/dsh").read_text(encoding="utf-8")))
            ok, detail, _ = rt.inspect_runtime(root, full=False)
            self.assertFalse(ok)
            self.assertIn("sha256 mismatch", detail)

    def test_tampered_non_key_file_fails_only_full_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "runtime"
            make_fake_runtime(root)
            target = root / "node_modules/pnpm/package.json"
            target.write_text(" " * target.stat().st_size, encoding="utf-8")
            ok_fast, _detail, _ = rt.inspect_runtime(root, full=False)
            self.assertTrue(ok_fast)
            ok_full, detail, _ = rt.inspect_runtime(root, full=True)
            self.assertFalse(ok_full)
            self.assertIn("sha256 mismatch", detail)

    def test_platform_and_arch_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "runtime"
            make_fake_runtime(root, platform="darwin")
            ok, detail, _ = rt.inspect_runtime(root, full=False)
            self.assertFalse(ok)
            self.assertIn("platform", detail)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "runtime"
            make_fake_runtime(root, arch="arm64" if rt.current_arch() != "arm64" else "x64")
            ok, detail, _ = rt.inspect_runtime(root, full=False)
            self.assertFalse(ok)
            self.assertIn("arch", detail)

    def test_path_traversal_manifest_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "runtime"
            manifest = make_fake_runtime(root)
            manifest["files"][0]["path"] = "../escape"
            (root / rt.RUNTIME_FILE).write_text(json.dumps(manifest), encoding="utf-8")
            ok, detail, _ = rt.inspect_runtime(root, full=False)
            self.assertFalse(ok)
            self.assertIn("unsafe", detail)

    def test_payload_digest_is_order_independent(self):
        entries = [
            {"path": "b", "bytes": 1, "sha256": "0" * 64},
            {"path": "a", "bytes": 2, "sha256": "1" * 64},
        ]
        self.assertEqual(rt.payload_digest(entries), rt.payload_digest(list(reversed(entries))))


class RuntimeInstallTests(unittest.TestCase):
    def test_install_from_directory_keeps_previous(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source = base / "source"
            make_fake_runtime(source, version="0.3.0")
            target = base / "app" / "runtime"
            target.mkdir(parents=True)
            (target / "sentinel").write_text("old", encoding="utf-8")
            ok, detail, manifest = rt.install_runtime(source, target)
            self.assertTrue(ok, detail)
            self.assertEqual(manifest["release"]["version"], "0.3.0")
            self.assertFalse((target / "sentinel").exists())
            self.assertEqual((target.with_name("runtime.previous") / "sentinel").read_text(encoding="utf-8"), "old")
            ok2, detail2, _ = rt.inspect_runtime(target, full=True)
            self.assertTrue(ok2, detail2)

    def test_install_from_archive_with_top_level_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source = base / "source"
            make_fake_runtime(source, version="0.3.0")
            archive = base / "bundle.tar.xz"
            with tarfile.open(archive, "w:xz") as tar:
                tar.add(source, arcname="runtime")
            target = base / "app" / "runtime"
            ok, detail, manifest = rt.install_runtime(archive, target)
            self.assertTrue(ok, detail)
            self.assertEqual(manifest["release"]["version"], "0.3.0")
            self.assertTrue((target / "bin/dsh").is_file())

    def test_corrupt_source_does_not_replace_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source = base / "source"
            make_fake_runtime(source, version="0.3.0")
            (source / "bin/node").write_text("tampered", encoding="utf-8")
            target = base / "app" / "runtime"
            target.mkdir(parents=True)
            (target / "keep").write_text("ok", encoding="utf-8")
            ok, detail, _ = rt.install_runtime(source, target)
            self.assertFalse(ok)
            self.assertIn("size mismatch", detail)
            self.assertEqual((target / "keep").read_text(encoding="utf-8"), "ok")
            self.assertFalse(target.with_name("runtime.previous").exists())


class BundledResolutionTests(unittest.TestCase):
    def test_bundled_runtime_is_used_before_system_dsh(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "runtime"
            make_fake_runtime(root)
            command, notes = dd.resolve_dsh_command(
                None, None, runtime_dir=root, runtime_mode="bundled"
            )
            self.assertEqual(command, [str(root / "bin" / "dsh")])
            self.assertEqual(notes, [])

    def test_missing_bundled_runtime_in_strict_mode_returns_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "missing"
            command, notes = dd.resolve_dsh_command(
                None, None, runtime_dir=root, runtime_mode="bundled"
            )
            self.assertIsNone(command)
            self.assertTrue(any("bundled runtime" in note for note in notes))


if __name__ == "__main__":
    unittest.main()
