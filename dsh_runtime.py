#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Bundled Linux runtime layout, manifest validation and atomic replacement.

A runtime directory contains ``runtime.json`` (schema compatible with the
official desktop runtime manifest: release/platform/arch/sharedPackages/files)
plus ``bin/node``, ``bin/dsh``, ``bin/pnpm`` and the bundled npm packages.
Only the Python standard library is used.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tarfile
import uuid
import zipfile
from pathlib import Path
from typing import Optional

RUNTIME_FILE = "runtime.json"
SCHEMA_VERSION = 1
KEY_FILES = (
    "bin/node",
    "bin/dsh",
    "node_modules/@deepseek-ai/dsh/package.json",
    "node_modules/@deepseek-ai/dsh/lib/bin.js",
)
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
RUNTIME_MODES = ("auto", "bundled", "system")


class RuntimeInstallError(Exception):
    pass


def current_platform() -> str:
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform in ("win32", "cygwin"):
        return "win32"
    return sys.platform


def current_arch() -> str:
    machine = (os.uname().machine if hasattr(os, "uname") else os.environ.get("PROCESSOR_ARCHITECTURE", "")).lower()
    if machine in ("x86_64", "amd64", "x64"):
        return "x64"
    if machine in ("aarch64", "arm64"):
        return "arm64"
    return machine or "unknown"


def valid_runtime_mode(value: object) -> str:
    return value if isinstance(value, str) and value in RUNTIME_MODES else "auto"


def file_sha256(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def payload_digest(entries: list[dict]) -> str:
    """Stable digest over sorted path:sha256:bytes lines."""
    lines = []
    for entry in sorted(entries, key=lambda item: str(item.get("path", ""))):
        lines.append(f"{entry.get('path')}:{entry.get('sha256')}:{entry.get('bytes')}\n")
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


def _safe_relative_path(value: object) -> Optional[str]:
    if not isinstance(value, str) or not value or value.startswith("/") or "\\" in value:
        return None
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    return value


def inspect_runtime(
    runtime_dir: Path,
    *,
    full: bool = False,
    check_platform: bool = True,
) -> tuple[bool, str, Optional[dict]]:
    """Validate a runtime directory; return (ok, reason, manifest)."""
    root = Path(runtime_dir).expanduser()
    if not root.is_dir():
        return False, "runtime directory not found", None
    manifest_path = root / RUNTIME_FILE
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False, f"{RUNTIME_FILE} not found", None
    except (OSError, UnicodeError, ValueError) as exc:
        return False, f"invalid {RUNTIME_FILE}: {exc}", None
    if not isinstance(data, dict):
        return False, "invalid runtime manifest", None
    if data.get("schemaVersion") != SCHEMA_VERSION:
        return False, "unsupported runtime schemaVersion", None
    release = data.get("release")
    if not isinstance(release, dict) or not isinstance(release.get("version"), str) or not release["version"]:
        return False, "invalid runtime release", None
    if check_platform:
        if data.get("platform") != current_platform():
            return False, f"runtime platform {data.get('platform')!r} does not match {current_platform()}", None
        if data.get("arch") != current_arch():
            return False, f"runtime arch {data.get('arch')!r} does not match {current_arch()}", None
    files = data.get("files")
    if not isinstance(files, list) or not files:
        return False, "runtime files list is empty", None
    seen: set[str] = set()
    entries: dict[str, dict] = {}
    try:
        root_resolved = root.resolve()
    except OSError:
        root_resolved = root
    for entry in files:
        if not isinstance(entry, dict):
            return False, "invalid runtime file entry", None
        rel = _safe_relative_path(entry.get("path"))
        if rel is None:
            return False, "unsafe runtime file path", None
        if rel in seen:
            return False, f"duplicate runtime file path: {rel}", None
        seen.add(rel)
        size = entry.get("bytes")
        sha = entry.get("sha256")
        executable = entry.get("executable")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            return False, f"invalid size for {rel}", None
        if not isinstance(sha, str) or not SHA256_RE.match(sha):
            return False, f"invalid sha256 for {rel}", None
        if not isinstance(executable, bool):
            return False, f"invalid executable flag for {rel}", None
        target = root / rel
        if full or rel in KEY_FILES:
            try:
                if root_resolved not in target.resolve().parents:
                    return False, f"runtime file escapes runtime directory: {rel}", None
            except OSError:
                return False, f"cannot resolve runtime file: {rel}", None
        try:
            info = os.lstat(target)
        except FileNotFoundError:
            return False, f"missing runtime file: {rel}", None
        except OSError as exc:
            return False, f"cannot inspect runtime file {rel}: {exc}", None
        if not stat.S_ISREG(info.st_mode):
            return False, f"runtime path is not a regular file: {rel}", None
        if info.st_size != size:
            return False, f"size mismatch: {rel}", None
        entries[rel] = entry
    if full:
        for rel, entry in entries.items():
            try:
                actual = file_sha256(root / rel)
            except OSError as exc:
                return False, f"cannot hash runtime file {rel}: {exc}", None
            if actual != entry["sha256"]:
                return False, f"sha256 mismatch: {rel}", None
        expected = data.get("payloadDigest")
        if expected is not None:
            if not isinstance(expected, str) or not SHA256_RE.match(expected):
                return False, "invalid runtime payloadDigest", None
            if payload_digest(files) != expected:
                return False, "runtime payloadDigest mismatch", None
    else:
        for rel in KEY_FILES:
            entry = entries.get(rel)
            if entry is None:
                return False, f"missing runtime key file: {rel}", None
            try:
                actual = file_sha256(root / rel)
            except OSError as exc:
                return False, f"cannot hash runtime file {rel}: {exc}", None
            if actual != entry["sha256"]:
                return False, f"sha256 mismatch: {rel}", None
    return True, "", data


def _extract_tar(archive: Path, destination: Path) -> None:
    with tarfile.open(archive, "r:*") as tar:
        members = tar.getmembers()
        for member in members:
            name = member.name.replace("\\", "/")
            if member.issym() or member.islnk():
                raise RuntimeInstallError("runtime archive contains symbolic links")
            parts = [part for part in name.split("/") if part and part != "."]
            if any(part == ".." for part in parts):
                raise RuntimeInstallError("unsafe path in runtime archive")
            if member.isdir():
                (destination / "/".join(parts)).mkdir(parents=True, exist_ok=True)
                continue
            if not member.isfile():
                continue
            rel = _safe_relative_path("/".join(parts))
            if rel is None:
                raise RuntimeInstallError("unsafe path in runtime archive")
            target = destination / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(member)
            if source is None:
                raise RuntimeInstallError(f"cannot read archive member {member.name}")
            with open(target, "wb") as handle:
                shutil.copyfileobj(source, handle)
            os.chmod(target, member.mode & 0o777)


def _extract_zip(archive: Path, destination: Path) -> None:
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            parts = [part for part in name.split("/") if part and part != "."]
            if any(part == ".." for part in parts):
                raise RuntimeInstallError("unsafe path in runtime archive")
            if info.is_dir() or name.endswith("/"):
                (destination / "/".join(parts)).mkdir(parents=True, exist_ok=True)
                continue
            rel = _safe_relative_path("/".join(parts))
            if rel is None:
                raise RuntimeInstallError("unsafe path in runtime archive")
            target = destination / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as source, open(target, "wb") as handle:
                shutil.copyfileobj(source, handle)
            mode = (info.external_attr >> 16) & 0o777
            os.chmod(target, mode or 0o644)


def _locate_runtime_root(staging: Path) -> Path:
    if (staging / RUNTIME_FILE).is_file():
        return staging
    children = [item for item in staging.iterdir() if item.is_dir()]
    if len(children) == 1 and (children[0] / RUNTIME_FILE).is_file():
        return children[0]
    raise RuntimeInstallError("runtime.json not found in the supplied source")


def _remove_tree(path: Path) -> None:
    if path.exists() or path.is_symlink():
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            try:
                path.unlink()
            except OSError:
                pass


def install_runtime(
    source: Path,
    target: Path,
    *,
    keep_previous: bool = True,
) -> tuple[bool, str, Optional[dict]]:
    """Validate source and atomically replace target, keeping target.previous."""
    source = Path(source).expanduser()
    target = Path(target).expanduser()
    if not source.exists():
        return False, f"runtime source not found: {source}", None
    if not target.is_absolute():
        return False, "runtime target must be absolute", None
    target.parent.mkdir(parents=True, exist_ok=True)
    staging_parent = target.parent / f".{target.name}-staging-{uuid.uuid4().hex[:12]}"
    previous = target.with_name(target.name + ".previous")
    try:
        staging_parent.mkdir(parents=True, exist_ok=False)
        if source.is_dir():
            root = staging_parent / "tree"
            shutil.copytree(source, root, symlinks=False)
        elif source.is_file():
            lower = source.name.lower()
            extracted = staging_parent / "extracted"
            extracted.mkdir()
            if lower.endswith((".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar")):
                _extract_tar(source, extracted)
            elif lower.endswith(".zip"):
                _extract_zip(source, extracted)
            else:
                return False, "unsupported runtime archive format", None
            root = _locate_runtime_root(extracted)
        else:
            return False, "runtime source must be a directory or archive", None
        ok, detail, manifest = inspect_runtime(root, full=True)
        if not ok:
            return False, detail, None
        if manifest is None:
            return False, "runtime manifest unavailable", None
        if target.exists():
            if previous.exists() or previous.is_symlink():
                _remove_tree(previous)
            os.rename(target, previous)
        moved = False
        try:
            os.rename(root, target)
            moved = True
            check_ok, check_detail, _ = inspect_runtime(target, full=False)
            if not check_ok:
                raise RuntimeInstallError(check_detail)
        except Exception as exc:
            if moved and (target.exists() or target.is_symlink()):
                _remove_tree(target)
            if previous.exists() and not (target.exists() or target.is_symlink()):
                try:
                    os.rename(previous, target)
                except OSError:
                    pass
            return False, f"runtime install failed: {exc}", None
        if not keep_previous and previous.exists():
            _remove_tree(previous)
        return True, "", manifest
    except RuntimeInstallError as exc:
        return False, str(exc), None
    except OSError as exc:
        return False, f"runtime install failed: {exc}", None
    finally:
        _remove_tree(staging_parent)
