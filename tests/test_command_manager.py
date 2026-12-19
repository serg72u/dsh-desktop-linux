"""Unit tests for the ownership-safe dsh command manager (no display/network)."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import dsh_command_manager as cm  # noqa: E402


class CommandManagerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.directory = self.root / "bin"
        self.destination = self.directory / "dsh"
        self.launcher = self.root / "launcher.sh"
        self.launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.launcher.chmod(0o755)

    def tearDown(self):
        self._tmp.cleanup()

    def _inspect(self):
        return cm.inspect_command(self.destination, self.launcher)

    def test_inspect_empty_state(self):
        state = self._inspect()
        self.assertEqual(len(state["fingerprint"]), 64)
        self.assertFalse(state["managed"])
        self.assertFalse(state["occupied"])
        self.assertFalse(state["available"])
        self.assertEqual(state["destination"], str(self.destination))
        self.assertEqual(state["launcher"], str(self.launcher))

    def test_install_repair_remove(self):
        state0 = self._inspect()
        state1 = cm.install_command(self.destination, self.launcher, state0["fingerprint"])
        self.assertTrue(state1["managed"])
        self.assertTrue(state1["available"])
        self.assertEqual(state1["kind"], "symlink")
        self.assertEqual(state1["target"], str(self.launcher))
        receipt = json.loads(cm.receipt_path(self.destination).read_text(encoding="utf-8"))
        self.assertEqual(receipt["schemaVersion"], 1)
        self.assertEqual(receipt["launcher"], str(self.launcher))
        self.assertNotIn("backup", receipt)

        state2 = cm.install_command(self.destination, self.launcher, state1["fingerprint"])
        self.assertTrue(state2["managed"])
        self.assertNotEqual(state2["fingerprint"], state1["fingerprint"])

        state3 = cm.remove_command(self.destination, self.launcher, state2["fingerprint"])
        self.assertFalse(state3["managed"])
        self.assertEqual(state3["kind"], "missing")
        self.assertFalse(self.destination.exists() or self.destination.is_symlink())
        self.assertFalse(cm.receipt_path(self.destination).exists())

    def test_foreign_file_is_backed_up_and_restored(self):
        self.directory.mkdir()
        self.destination.write_text("old command\n", encoding="utf-8")
        self.destination.chmod(0o755)
        state0 = self._inspect()
        self.assertTrue(state0["occupied"])
        self.assertFalse(state0["managed"])
        state1 = cm.install_command(self.destination, self.launcher, state0["fingerprint"])
        self.assertTrue(state1["managed"])
        self.assertIn("backup", state1)
        backup = Path(state1["backup"])
        self.assertTrue(backup.exists())
        self.assertEqual(backup.read_text(encoding="utf-8"), "old command\n")

        state2 = cm.remove_command(self.destination, self.launcher, state1["fingerprint"])
        self.assertFalse(state2["managed"])
        self.assertTrue(state2["occupied"])
        self.assertEqual(self.destination.read_text(encoding="utf-8"), "old command\n")
        self.assertFalse(backup.exists())
        self.assertFalse(cm.receipt_path(self.destination).exists())

    def test_stale_expected_keeps_foreign_file(self):
        self.directory.mkdir()
        self.destination.write_text("first\n", encoding="utf-8")
        state = self._inspect()
        self.destination.write_text("changed\n", encoding="utf-8")
        with self.assertRaises(cm.CommandInstallationError) as ctx:
            cm.install_command(self.destination, self.launcher, state["fingerprint"])
        self.assertEqual(ctx.exception.code, "ESTALE")
        self.assertEqual(self.destination.read_text(encoding="utf-8"), "changed\n")

    def test_stale_remove_keeps_replaced_entry(self):
        state0 = self._inspect()
        state1 = cm.install_command(self.destination, self.launcher, state0["fingerprint"])
        self.destination.unlink()
        self.destination.write_text("someone else\n", encoding="utf-8")
        with self.assertRaises(cm.CommandInstallationError) as ctx:
            cm.remove_command(self.destination, self.launcher, state1["fingerprint"])
        self.assertEqual(ctx.exception.code, "ESTALE")
        self.assertEqual(self.destination.read_text(encoding="utf-8"), "someone else\n")

    def test_changed_backup_refuses_remove(self):
        self.directory.mkdir()
        self.destination.write_text("old\n", encoding="utf-8")
        state0 = self._inspect()
        state1 = cm.install_command(self.destination, self.launcher, state0["fingerprint"])
        backup = Path(state1["backup"])
        backup.write_text("tampered\n", encoding="utf-8")
        with self.assertRaises(cm.CommandInstallationError) as ctx:
            cm.remove_command(self.destination, self.launcher, state1["fingerprint"])
        self.assertEqual(ctx.exception.code, "EOWNERSHIP")
        self.assertTrue(state1["managed"])
        self.assertTrue(self.destination.is_symlink())

    def test_unsupported_directory_is_refused(self):
        self.destination.mkdir(parents=True)
        state = self._inspect()
        self.assertEqual(state["kind"], "unsupported")
        with self.assertRaises(cm.CommandInstallationError) as ctx:
            cm.install_command(self.destination, self.launcher, state["fingerprint"])
        self.assertEqual(ctx.exception.code, "EUNSUPPORTED")
        self.assertTrue(self.destination.is_dir())

    def test_stale_lock_is_taken_over(self):
        self.destination.parent.mkdir(parents=True)
        lock = cm.receipt_path(self.destination).with_name(
            cm.receipt_path(self.destination).name + ".lock"
        )
        lock.write_text("2147483647\n", encoding="utf-8")
        state0 = self._inspect()
        state1 = cm.install_command(self.destination, self.launcher, state0["fingerprint"])
        self.assertTrue(state1["managed"])
        self.assertFalse(lock.exists())

    def test_live_lock_is_respected(self):
        self.destination.parent.mkdir(parents=True)
        lock = cm.receipt_path(self.destination).with_name(
            cm.receipt_path(self.destination).name + ".lock"
        )
        lock.write_text(f"{os.getpid()}\n", encoding="utf-8")
        state0 = self._inspect()
        with mock.patch.object(cm, "LOCK_WAIT_SECONDS", 0.05):
            with self.assertRaises(cm.CommandInstallationError) as ctx:
                cm.install_command(self.destination, self.launcher, state0["fingerprint"])
        self.assertEqual(ctx.exception.code, "EBUSY")
        self.assertTrue(lock.exists())
        lock.unlink()

    def test_relative_paths_rejected(self):
        with self.assertRaises(cm.CommandInstallationError) as ctx:
            cm.inspect_command(Path("dsh"), self.launcher)
        self.assertEqual(ctx.exception.code, "EINVAL")


if __name__ == "__main__":
    unittest.main()
