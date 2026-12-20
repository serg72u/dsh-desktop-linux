#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the optional self-contained Linux runtime bundle for DSH Desktop.

Collects:
  * Node.js (from --node or a compatible node in PATH),
  * the public @deepseek-ai/dsh package with its resolved node_modules,
  * pnpm (downloaded from the npm registry, default 11.28.5),
  * bin/node, bin/dsh, bin/pnpm wrappers,
  * runtime.json with per-file sha256/size/executable and payloadDigest.

The resulting directory can be copied by install.sh into
~/.local/share/dsh-desktop/runtime and is validated by dsh_runtime.py.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import dsh_runtime  # noqa: E402

NODE_MIN_24 = (24, 22, 3)
NODE_MIN_26 = (26, 13, 1)
PNPM_DEFAULT = "11.28.5"

WRAPPER_TEMPLATE = """#!/bin/sh
set -e
launcher=$0
while [ -L "$launcher" ]; do
  directory=$(CDPATH= cd -- "$(dirname -- "$launcher")" && pwd -P)
  target=$(readlink "$launcher")
  case "$target" in
    /*) launcher=$target ;;
    *) launcher=$directory/$target ;;
  esac
done
runtime_dir=$(CDPATH= cd -- "$(dirname -- "$launcher")/.." && pwd -P)
PATH="$runtime_dir/bin:$runtime_dir/node_modules/.bin:$PATH"
export PATH
exec "$runtime_dir/bin/node" "$runtime_dir/{target}" "$@"
"""


def log(message: str) -> None:
    print(f"[build-runtime] {message}", file=sys.stderr, flush=True)


def parse_version(value: str) -> tuple[int, int, int]:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", value or "")
    if match is None:
        raise ValueError(f"cannot parse version {value!r}")
    return tuple(int(part) for part in match.groups())


def node_supported(version: str) -> bool:
    parsed = parse_version(version)
    if parsed[0] == 24:
        return parsed >= NODE_MIN_24
    if parsed[0] == 26:
        return parsed >= NODE_MIN_26
    return parsed[0] > 26


def node_version_of(node: Path) -> str:
    result = subprocess.run(
        [str(node), "-p", "process.versions.node"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"cannot execute node {node}: {result.stderr.strip()}")
    return result.stdout.strip()


def find_node(explicit: str | None) -> tuple[Path, str]:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    which = shutil.which("node")
    if which:
        candidates.append(Path(which))
    nvm_bins = sorted(
        Path.home().glob(".nvm/versions/node/*/bin/node"),
        key=lambda item: item.parent.parent.name,
        reverse=True,
    )
    candidates.extend(nvm_bins)
    seen = set()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if str(resolved) in seen or not resolved.is_file() or not os.access(resolved, os.X_OK):
            continue
        seen.add(str(resolved))
        try:
            version = node_version_of(resolved)
        except Exception as exc:
            log(f"skip node {candidate}: {exc}")
            continue
        if node_supported(version):
            return resolved, version
        log(f"skip node {candidate}: {version} does not satisfy ^24.22.3 || >=26.13.1")
    raise SystemExit("build-runtime: no Node.js satisfying ^24.22.3 || >=26.13.1 found; pass --node PATH")


def find_dsh_package(explicit: str | None) -> tuple[Path, dict]:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    which = shutil.which("dsh")
    if which:
        target = Path(which).resolve()
        if target.name == "bin.js" and target.parent.name == "lib":
            candidates.append(target.parent.parent)
        candidates.append(target.parent)
    for candidate in candidates:
        package_file = candidate / "package.json"
        try:
            package = json.loads(package_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        if package.get("name") != "@deepseek-ai/dsh":
            continue
        if not (candidate / "lib" / "bin.js").is_file():
            continue
        return candidate, package
    raise SystemExit("build-runtime: @deepseek-ai/dsh package not found; pass --dsh-package DIR or install it with npm")


def verify_symlinks_inside(package: Path) -> None:
    package_resolved = package.resolve()
    for current, dirs, files in os.walk(package, followlinks=False):
        for name in list(dirs) + list(files):
            item = Path(current) / name
            if item.is_symlink():
                target = item.resolve()
                if package_resolved not in target.parents and target != package_resolved:
                    raise SystemExit(f"build-runtime: package symlink escapes package: {item} -> {target}")


def copy_dsh_package(package_dir: Path, runtime_root: Path) -> None:
    verify_symlinks_inside(package_dir)
    destination = runtime_root / "node_modules" / "@deepseek-ai" / "dsh"
    destination.parent.mkdir(parents=True, exist_ok=True)
    log(f"copying {package_dir} -> {destination}")
    shutil.copytree(package_dir, destination, symlinks=False, copy_function=shutil.copy2)


def download_pnpm(version: str, cache_dir: Path) -> Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    tarball = cache_dir / f"pnpm-{version}.tgz"
    metadata_path = cache_dir / f"pnpm-{version}.json"
    if tarball.is_file() and metadata_path.is_file():
        return tarball
    metadata_url = f"https://registry.npmjs.org/pnpm/{version}"
    log(f"fetching pnpm {version} metadata")
    with urllib.request.urlopen(
        urllib.request.Request(metadata_url, headers={"User-Agent": "dsh-desktop-build/1.2.0"}),
        timeout=30,
    ) as response:
        metadata = json.load(response)
    tarball_url = metadata.get("dist", {}).get("tarball")
    integrity = metadata.get("dist", {}).get("integrity")
    if not isinstance(tarball_url, str):
        raise SystemExit("build-runtime: pnpm registry metadata has no tarball")
    log(f"fetching {tarball_url}")
    with urllib.request.urlopen(
        urllib.request.Request(tarball_url, headers={"User-Agent": "dsh-desktop-build/1.2.0"}),
        timeout=120,
    ) as response:
        data = response.read()
    if isinstance(integrity, str) and integrity.startswith("sha512-"):
        expected = base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")
        if expected != integrity[len("sha512-") :]:
            raise SystemExit("build-runtime: pnpm tarball integrity mismatch")
    tarball.write_bytes(data)
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
    return tarball


def extract_pnpm(tarball: Path, runtime_root: Path) -> None:
    destination = runtime_root / "node_modules" / "pnpm"
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    with tarfile.open(tarball, "r:gz") as tar:
        for member in tar.getmembers():
            name = member.name.replace("\\", "/")
            parts = [part for part in name.split("/") if part and part != "."]
            if parts and parts[0] == "package":
                parts = parts[1:]
            if not parts or any(part == ".." for part in parts):
                if any(part == ".." for part in parts):
                    raise SystemExit("build-runtime: unsafe path in pnpm tarball")
                continue
            if member.issym() or member.islnk():
                continue
            target = destination.joinpath(*parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if not member.isfile():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(member)
            if source is None:
                continue
            with open(target, "wb") as handle:
                shutil.copyfileobj(source, handle)
            os.chmod(target, member.mode & 0o777)


def write_wrapper(path: Path, target: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(WRAPPER_TEMPLATE.format(target=target), encoding="utf-8")
    path.chmod(0o755)


def scan_shared_packages(runtime_root: Path) -> list[dict]:
    packages: dict[str, dict] = {}
    for node_modules in runtime_root.rglob("node_modules"):
        if not node_modules.is_dir():
            continue
        scope = node_modules / "@deepseek-ai"
        if not scope.is_dir():
            continue
        for child in scope.iterdir():
            package_file = child / "package.json"
            if not package_file.is_file():
                continue
            try:
                package = json.loads(package_file.read_text(encoding="utf-8"))
            except Exception:
                continue
            name = package.get("name")
            version = package.get("version")
            if not isinstance(name, str) or not isinstance(version, str):
                continue
            rel = child.relative_to(runtime_root).as_posix()
            if "node_modules" not in rel:
                continue
            packages[rel] = {"name": name, "version": version, "path": rel}
    return [packages[key] for key in sorted(packages)]


def scan_files(runtime_root: Path) -> list[dict]:
    files: list[dict] = []
    for current, dirs, names in os.walk(runtime_root, followlinks=False):
        for name in list(dirs):
            item = Path(current) / name
            if item.is_symlink():
                raise SystemExit(f"build-runtime: symlink in runtime tree: {item}")
        for name in names:
            item = Path(current) / name
            if item.is_symlink():
                raise SystemExit(f"build-runtime: symlink in runtime tree: {item}")
            rel = item.relative_to(runtime_root).as_posix()
            if rel == dsh_runtime.RUNTIME_FILE:
                continue
            info = item.stat()
            files.append(
                {
                    "path": rel,
                    "bytes": info.st_size,
                    "sha256": dsh_runtime.file_sha256(item),
                    "executable": bool(info.st_mode & 0o111),
                }
            )
    files.sort(key=lambda entry: entry["path"])
    return files


def run_command(args: list[str]) -> None:
    log(" ".join(args))
    result = subprocess.run(args, check=False)
    if result.returncode != 0:
        raise SystemExit(f"build-runtime: command failed with {result.returncode}: {' '.join(args)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a self-contained Linux runtime bundle for DSH Desktop")
    parser.add_argument("--output", default=str(ROOT / "dist" / "runtime"), help="output runtime directory")
    parser.add_argument("--node", help="path to a compatible Node.js binary")
    parser.add_argument("--dsh-package", help="path to the installed @deepseek-ai/dsh package")
    parser.add_argument("--pnpm-version", default=PNPM_DEFAULT)
    parser.add_argument("--cache-dir", default=str(ROOT / "dist" / "cache"))
    parser.add_argument("--archive", help="optional archive path (.tar.zst/.tar.gz/.tar.xz)")
    args = parser.parse_args(argv)
    if dsh_runtime.current_platform() != "linux":
        raise SystemExit("build-runtime: only Linux bundles are supported")
    node_path, node_version = find_node(args.node)
    package_dir, dsh_package = find_dsh_package(args.dsh_package)
    dsh_version = dsh_package.get("version", "unknown")
    log(f"node {node_version}: {node_path}")
    log(f"dsh {dsh_version}: {package_dir}")
    output = Path(args.output).expanduser()
    if not output.is_absolute():
        output = (Path.cwd() / output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = output.parent / f".{output.name}-build-{uuid.uuid4().hex[:10]}"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        (staging / "bin").mkdir()
        log(f"copying node -> bin/node")
        shutil.copy2(node_path, staging / "bin" / "node")
        (staging / "bin" / "node").chmod(0o755)
        node_license = node_path.parent.parent / "LICENSE"
        if node_license.is_file():
            (staging / "licenses").mkdir()
            shutil.copy2(node_license, staging / "licenses" / "node-LICENSE")
        copy_dsh_package(package_dir, staging)
        tarball = download_pnpm(args.pnpm_version, Path(args.cache_dir).expanduser())
        log(f"extracting pnpm -> node_modules/pnpm")
        extract_pnpm(tarball, staging)
        pnpm_package_file = staging / "node_modules" / "pnpm" / "package.json"
        pnpm_version = json.loads(pnpm_package_file.read_text(encoding="utf-8")).get("version", args.pnpm_version)
        pnpm_license = staging / "node_modules" / "pnpm" / "LICENSE"
        if pnpm_license.is_file():
            (staging / "licenses").mkdir(exist_ok=True)
            shutil.copy2(pnpm_license, staging / "licenses" / "pnpm-LICENSE")
        write_wrapper(staging / "bin" / "dsh", "node_modules/@deepseek-ai/dsh/lib/bin.js")
        write_wrapper(staging / "bin" / "pnpm", "node_modules/pnpm/bin/pnpm.mjs")
        log("hashing runtime files")
        files = scan_files(staging)
        shared = scan_shared_packages(staging)
        manifest = {
            "schemaVersion": 1,
            "release": {
                "version": dsh_version,
                "nodeVersion": node_version,
                "pnpmVersion": pnpm_version,
            },
            "platform": dsh_runtime.current_platform(),
            "arch": dsh_runtime.current_arch(),
            "payloadDigest": dsh_runtime.payload_digest(files),
            "sharedPackages": shared,
            "files": files,
        }
        manifest_path = staging / dsh_runtime.RUNTIME_FILE
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        ok, detail, _ = dsh_runtime.inspect_runtime(staging, full=True)
        if not ok:
            raise SystemExit(f"build-runtime: validation failed: {detail}")
        previous = output.with_name(output.name + ".previous")
        if output.exists():
            if previous.exists():
                shutil.rmtree(previous)
            os.rename(output, previous)
        os.rename(staging, output)
        if previous.exists():
            shutil.rmtree(previous)
        log(f"runtime ready: {output} ({len(files)} files)")
        if args.archive:
            archive = Path(args.archive).expanduser()
            if not archive.is_absolute():
                archive = (Path.cwd() / archive).resolve()
            archive.parent.mkdir(parents=True, exist_ok=True)
            name = archive.name.lower()
            if name.endswith(".tar.zst"):
                run_command(["tar", "-C", str(output), "--use-compress-program=zstd -3 -T0", "-cf", str(archive), "."])
            elif name.endswith((".tar.gz", ".tgz")):
                run_command(["tar", "-C", str(output), "-czf", str(archive), "."])
            elif name.endswith((".tar.xz", ".txz")):
                run_command(["tar", "-C", str(output), "-cJf", str(archive), "."])
            else:
                raise SystemExit("build-runtime: archive must end with .tar.zst, .tar.gz or .tar.xz")
        print(
            json.dumps(
                {
                    "output": str(output),
                    "dshVersion": dsh_version,
                    "nodeVersion": node_version,
                    "pnpmVersion": pnpm_version,
                    "files": len(files),
                    "bytes": sum(entry["bytes"] for entry in files),
                    "payloadDigest": manifest["payloadDigest"],
                    "archive": str(Path(args.archive).expanduser().resolve()) if args.archive else None,
                },
                ensure_ascii=False,
            )
        )
        return 0
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
