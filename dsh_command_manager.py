#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ownership-safe management of the ``dsh`` command in the user's PATH.

The desktop shell installs a managed symbolic link to its own stable
launcher.  A small receipt next to the link records the launcher, the
installed link fingerprint and an optional backup of the entry that was
displaced by the installation.  Operations never overwrite a foreign entry
without preserving it, are protected by a PID lock and refuse to follow or
remove entries that changed after the user confirmed the action.

Only the Python standard library is used so this module can be tested
without GTK or a display.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import time
import uuid
from pathlib import Path
from typing import Optional

RECEIPT_NAME = ".dsh-desktop-command.json"
BACKUP_PREFIX = ".dsh-command-backup-"
BACKUP_RE = re.compile(r"^\.dsh-command-backup-[0-9a-f-]{36}$")
FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")
LOCK_RETRY_INITIAL_SECONDS = 0.02
LOCK_RETRY_MAX_SECONDS = 0.2
LOCK_WAIT_SECONDS = 5.0


class CommandInstallationError(Exception):
    """Typed failure for command-management operations."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _digest(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def receipt_path(destination: Path) -> Path:
    return destination.parent / RECEIPT_NAME


def read_entry(path: Path) -> dict:
    """Describe one filesystem entry without following symlinks."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return {"kind": "missing", "fingerprint": _digest("missing")}
    except OSError as exc:
        raise CommandInstallationError("EIO", f"cannot inspect {path}: {exc}") from exc
    fields = [
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_gid,
        info.st_size,
        info.st_mtime_ns,
    ]
    fields = [str(item) for item in fields]
    if stat.S_ISLNK(info.st_mode):
        try:
            target = os.readlink(path)
        except OSError as exc:
            raise CommandInstallationError("EIO", f"cannot read link {path}: {exc}") from exc
        fingerprint = _digest({"kind": "symlink", "fields": fields, "target": target})
        return {"kind": "symlink", "fingerprint": fingerprint, "target": target}
    if stat.S_ISREG(info.st_mode):
        fingerprint = _digest({"kind": "file", "fields": fields})
        return {"kind": "file", "fingerprint": fingerprint}
    return {"kind": "unsupported", "fingerprint": _digest({"kind": "unsupported", "fields": fields})}


def available(path: Path) -> bool:
    """True when the path resolves to an executable regular file."""
    try:
        info = os.stat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and os.access(path, os.X_OK)


def _read_receipt(destination: Path) -> Optional[dict]:
    path = receipt_path(destination)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise CommandInstallationError("EIO", f"cannot inspect receipt {path}: {exc}") from exc
    if not stat.S_ISREG(info.st_mode) or info.st_size > 8192:
        raise CommandInstallationError("EOWNERSHIP", "Invalid command ownership record.")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        if isinstance(exc, OSError) and getattr(exc, "errno", None) == 2:
            return None
        raise CommandInstallationError("EOWNERSHIP", "Invalid command ownership record.") from exc
    if not isinstance(value, dict):
        raise CommandInstallationError("EOWNERSHIP", "Invalid command ownership record.")
    launcher = value.get("launcher")
    fingerprint = value.get("installedFingerprint")
    if (
        value.get("schemaVersion") != 1
        or not isinstance(launcher, str)
        or not os.path.isabs(launcher)
        or not isinstance(fingerprint, str)
        or not FINGERPRINT_RE.match(fingerprint)
    ):
        raise CommandInstallationError("EOWNERSHIP", "Invalid command ownership record.")
    backup = None
    raw_backup = value.get("backup")
    if raw_backup is not None:
        if not isinstance(raw_backup, dict):
            raise CommandInstallationError("EOWNERSHIP", "Invalid command backup record.")
        name = raw_backup.get("name")
        backup_fp = raw_backup.get("fingerprint")
        if (
            not isinstance(name, str)
            or not BACKUP_RE.match(name)
            or not isinstance(backup_fp, str)
            or not FINGERPRINT_RE.match(backup_fp)
        ):
            raise CommandInstallationError("EOWNERSHIP", "Invalid command backup record.")
        backup = {"name": name, "fingerprint": backup_fp}
    result = {
        "schemaVersion": 1,
        "launcher": launcher,
        "installedFingerprint": fingerprint,
    }
    if backup is not None:
        result["backup"] = backup
    return result


def _write_file_atomic(path: Path, content: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except Exception:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def _build_state(destination: Path, launcher: Path) -> dict:
    entry = read_entry(destination)
    receipt = _read_receipt(destination)
    managed = bool(
        receipt is not None
        and entry["kind"] == "symlink"
        and entry.get("target") == receipt["launcher"]
        and entry["fingerprint"] == receipt["installedFingerprint"]
    )
    state = {
        "fingerprint": _digest({"entry": entry["fingerprint"], "receipt": receipt}),
        "destination": str(destination),
        "launcher": str(launcher),
        "kind": entry["kind"],
        "managed": managed,
        "available": available(destination),
        "occupied": entry["kind"] != "missing",
    }
    if entry["kind"] == "symlink":
        state["target"] = entry.get("target")
    if receipt and receipt.get("backup"):
        state["backup"] = str(destination.parent / receipt["backup"]["name"])
    return state


def inspect_command(destination: Path, launcher: Path) -> dict:
    """Return the current managed/unmanaged state without changing files."""
    destination = Path(destination).expanduser()
    launcher = Path(launcher).expanduser()
    if not destination.is_absolute() or not launcher.is_absolute():
        raise CommandInstallationError("EINVAL", "Paths must be absolute.")
    return _build_state(destination, launcher)


def _holder_exited(record: str) -> bool:
    if not re.fullmatch(r"\d+\n", record):
        return False
    pid = int(record.strip())
    if pid <= 0 or pid > 2147483647 or pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    except OSError:
        return False
    return False


def _take_over_exited_lock(lock_path: Path) -> bool:
    try:
        record = lock_path.read_text(encoding="utf-8")
    except OSError:
        return False
    if not _holder_exited(record):
        return False
    claim = lock_path.with_name(
        f"{lock_path.name}.takeover-{hashlib.sha256(record.encode()).hexdigest()[:16]}"
    )
    try:
        fd = os.open(claim, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:
        return False
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(f"{os.getpid()}\n")
        try:
            if lock_path.read_text(encoding="utf-8") != record or not _holder_exited(record):
                return False
            try:
                os.unlink(lock_path)
            except OSError:
                return False
            return True
        except OSError:
            return False
    finally:
        try:
            os.unlink(claim)
        except OSError:
            pass


class _CommandLock:
    """PID-advisory lock around receipt read-modify-write cycles."""

    def __init__(self, destination: Path) -> None:
        self.path = receipt_path(destination).with_name(receipt_path(destination).name + ".lock")

    def __enter__(self) -> "_CommandLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + LOCK_WAIT_SECONDS
        delay = LOCK_RETRY_INITIAL_SECONDS
        while True:
            try:
                fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                if _take_over_exited_lock(self.path):
                    continue
            except PermissionError:
                # On some filesystems EPERM is returned for an existing lock.
                if not self.path.exists():
                    raise CommandInstallationError("EIO", "Cannot create command lock.")
            else:
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as handle:
                        handle.write(f"{os.getpid()}\n")
                except Exception:
                    try:
                        os.unlink(self.path)
                    except OSError:
                        pass
                    raise
                return self
            if time.monotonic() >= deadline:
                raise CommandInstallationError("EBUSY", "Another command-management operation is running.")
            time.sleep(delay)
            delay = min(delay * 2, LOCK_RETRY_MAX_SECONDS)

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        try:
            os.unlink(self.path)
        except OSError:
            pass


def _withdraw(destination: Path, entry: dict, prefix: str) -> Optional[Path]:
    if entry["kind"] == "missing":
        return None
    if entry["kind"] == "unsupported":
        raise CommandInstallationError("EUNSUPPORTED", "The command path is not a file or symbolic link.")
    moved = destination.parent / f"{prefix}{uuid.uuid4()}"
    try:
        os.rename(destination, moved)
    except OSError as exc:
        raise CommandInstallationError("EIO", f"cannot move {destination}: {exc}") from exc
    moved_entry = read_entry(moved)
    if moved_entry["fingerprint"] != entry["fingerprint"]:
        try:
            os.rename(moved, destination)
        except OSError:
            pass
        raise CommandInstallationError("ESTALE", "The command changed after confirmation.")
    return moved


def _restore_moved(moved: Optional[Path], destination: Path) -> None:
    if moved is None:
        return
    try:
        if destination.exists() or destination.is_symlink():
            # Only remove an entry that still matches what we created is the
            # caller's responsibility; here we preserve the backup by moving
            # it aside instead of overwriting.
            preserved = moved.parent / f"{BACKUP_PREFIX}{uuid.uuid4()}"
            os.rename(moved, preserved)
            return
        os.rename(moved, destination)
    except OSError:
        pass


def install_command(destination: Path, launcher: Path, expected: str) -> dict:
    """Install or repair a managed symlink after checking ``expected``."""
    destination = Path(destination).expanduser()
    launcher = Path(launcher).expanduser()
    if not destination.is_absolute() or not launcher.is_absolute():
        raise CommandInstallationError("EINVAL", "Paths must be absolute.")
    with _CommandLock(destination):
        entry = read_entry(destination)
        receipt = _read_receipt(destination)
        state = _build_state(destination, launcher)
        if state["fingerprint"] != expected:
            raise CommandInstallationError("ESTALE", "The command changed after confirmation.")
        if not available(launcher):
            raise CommandInstallationError("ENOENT", "The installed launcher is unavailable.")
        moved = _withdraw(destination, entry, BACKUP_PREFIX)
        created_entry = None
        try:
            try:
                os.symlink(str(launcher), destination)
            except OSError as exc:
                raise CommandInstallationError("EIO", f"cannot create command link: {exc}") from exc
            created_entry = read_entry(destination)
            if created_entry["kind"] != "symlink" or created_entry.get("target") != str(launcher):
                raise CommandInstallationError("EIO", "The command link was not created as expected.")
            backup = receipt.get("backup") if (state["managed"] or moved is None) and receipt else None
            if not state["managed"] and moved is not None:
                backup = {"name": moved.name, "fingerprint": entry["fingerprint"]}
            next_receipt = {
                "schemaVersion": 1,
                "launcher": str(launcher),
                "installedFingerprint": created_entry["fingerprint"],
            }
            if backup is not None:
                next_receipt["backup"] = backup
            _write_file_atomic(
                receipt_path(destination),
                json.dumps(next_receipt, ensure_ascii=False) + "\n",
            )
        except Exception:
            try:
                current = read_entry(destination)
                if created_entry is not None and current["fingerprint"] == created_entry["fingerprint"]:
                    os.unlink(destination)
            except OSError:
                pass
            _restore_moved(moved, destination)
            raise
        if state["managed"] and moved is not None:
            try:
                os.unlink(moved)
            except OSError:
                pass
        return _build_state(destination, launcher)


def remove_command(destination: Path, launcher: Path, expected: str) -> dict:
    """Remove only the recorded managed link and restore its backup."""
    destination = Path(destination).expanduser()
    launcher = Path(launcher).expanduser()
    if not destination.is_absolute() or not launcher.is_absolute():
        raise CommandInstallationError("EINVAL", "Paths must be absolute.")
    with _CommandLock(destination):
        entry = read_entry(destination)
        receipt = _read_receipt(destination)
        state = _build_state(destination, launcher)
        if state["fingerprint"] != expected:
            raise CommandInstallationError("ESTALE", "The command changed after confirmation.")
        if receipt is None:
            return state
        backup = receipt.get("backup")
        backup_path = destination.parent / backup["name"] if backup else None
        if state["managed"]:
            if backup is not None and backup_path is not None:
                backup_entry = read_entry(backup_path)
                if backup_entry["fingerprint"] != backup["fingerprint"]:
                    raise CommandInstallationError("EOWNERSHIP", "The previous command backup changed or is missing.")
            removed = _withdraw(destination, entry, ".dsh-command-remove-")
            try:
                if backup_path is not None:
                    os.rename(backup_path, destination)
                    restored = read_entry(destination)
                    if restored["fingerprint"] != backup["fingerprint"]:
                        raise CommandInstallationError("EOWNERSHIP", "The previous command backup changed during restoration.")
                os.unlink(receipt_path(destination))
            except Exception:
                try:
                    if destination.exists() or destination.is_symlink():
                        # A partially restored destination must be moved away
                        # before the managed link can be put back.
                        if backup_path is not None and not backup_path.exists():
                            os.rename(destination, backup_path)
                    if removed is not None and not (destination.exists() or destination.is_symlink()):
                        os.rename(removed, destination)
                except OSError:
                    pass
                raise
            if removed is not None:
                try:
                    os.unlink(removed)
                except OSError:
                    pass
        else:
            try:
                os.unlink(receipt_path(destination))
            except OSError:
                pass
        return _build_state(destination, launcher)
