"""Unit tests for pure shell helpers: URLs, redaction, settings, updates, crash reports."""

import base64
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import dsh_desktop as dd  # noqa: E402


class RedactionTests(unittest.TestCase):
    def test_token_query_is_redacted(self):
        line = "dsh web: http://127.0.0.1:3080/?token=abc123&x=1"
        self.assertEqual(
            dd.redact_sensitive(line),
            "dsh web: http://127.0.0.1:3080/?token=***&x=1",
        )

    def test_other_sensitive_parameters(self):
        line = "http://127.0.0.1/?a=1&api_key=secret&password=pw#frag"
        self.assertEqual(
            dd.redact_sensitive(line),
            "http://127.0.0.1/?a=1&api_key=***&password=***#frag",
        )

    def test_plain_text_unchanged(self):
        self.assertEqual(dd.redact_sensitive("hello world"), "hello world")


class UrlValidationTests(unittest.TestCase):
    def test_loopback_urls_accepted(self):
        for url in (
            "http://127.0.0.1:3080/?token=x",
            "http://localhost:3080/",
            "http://[::1]:3080/",
            "https://127.0.0.1:3443/",
        ):
            with self.subTest(url=url):
                self.assertEqual(dd.validate_ready_url(url), url)

    def test_non_loopback_and_bad_urls_rejected(self):
        for url in (
            "http://example.com/",
            "http://0.0.0.0:3080/",
            "file:///tmp/x",
            "http://user@127.0.0.1:3080/",
            "http://127.0.0.1:notaport/",
            "",
        ):
            with self.subTest(url=url):
                self.assertIsNone(dd.validate_ready_url(url))


class FilenameTests(unittest.TestCase):
    def test_path_and_control_characters_are_removed(self):
        self.assertEqual(dd.sanitize_filename("../../etc/passwd"), "passwd")
        self.assertEqual(dd.sanitize_filename("a\\b\x00c\x07.txt"), "bc.txt")
        self.assertEqual(dd.sanitize_filename("   "), "download")
        long_name = "x" * 500 + ".txt"
        self.assertLessEqual(len(dd.sanitize_filename(long_name).encode("utf-8")), 240)


class UpdateScheduleTests(unittest.TestCase):
    config = {"interval_seconds": 100, "max_backoff_seconds": 400, "jitter": 0.0}

    def test_success_resets_and_failure_backs_off(self):
        base, delay = dd.next_update_delay(400, False, self.config)
        self.assertEqual((base, delay), (100, 100))
        base, delay = dd.next_update_delay(100, True, self.config)
        self.assertEqual((base, delay), (200, 200))
        base, delay = dd.next_update_delay(200, True, self.config)
        self.assertEqual((base, delay), (400, 400))
        base, delay = dd.next_update_delay(400, True, self.config)
        self.assertEqual((base, delay), (400, 400))

    def test_jitter_bounds(self):
        config = {"interval_seconds": 100, "max_backoff_seconds": 400, "jitter": 0.2}
        base, low = dd.next_update_delay(100, True, config, rng=lambda: 0.0)
        self.assertEqual(base, 200)
        self.assertEqual(low, 160)
        _, high = dd.next_update_delay(100, True, config, rng=lambda: 1.0)
        self.assertEqual(high, 240)

    def test_env_overrides_and_validation(self):
        settings = dd.Settings()
        config, notes = dd.resolve_update_config(
            settings,
            {
                "DSH_DESKTOP_UPDATE_CHECK_INTERVAL_SECONDS": "120",
                "DSH_DESKTOP_UPDATE_CHECK_MAX_BACKOFF_SECONDS": "600",
                "DSH_DESKTOP_UPDATE_CHECK_JITTER": "0.1",
            },
        )
        self.assertEqual(config["interval_seconds"], 120)
        self.assertEqual(config["max_backoff_seconds"], 600)
        self.assertEqual(config["jitter"], 0.1)
        self.assertFalse(notes)

        config, notes = dd.resolve_update_config(
            settings,
            {"DSH_DESKTOP_UPDATE_CHECK_INTERVAL_SECONDS": "bad"},
        )
        self.assertEqual(config["interval_seconds"], dd.UPDATE_DEFAULT_INTERVAL_SECONDS)
        self.assertTrue(notes)

    def test_invalid_settings_values_fall_back(self):
        settings = dd.Settings()
        settings.updates = {
            "auto_check": False,
            "interval_seconds": 10,
            "max_backoff_seconds": 20,
            "jitter": 5,
        }
        config, notes = dd.resolve_update_config(settings, {})
        self.assertEqual(config["interval_seconds"], dd.UPDATE_DEFAULT_INTERVAL_SECONDS)
        self.assertEqual(config["max_backoff_seconds"], config["interval_seconds"])
        self.assertEqual(config["jitter"], dd.UPDATE_DEFAULT_JITTER)
        self.assertTrue(notes)


class ServerArgumentTests(unittest.TestCase):
    def test_normal_launch_uses_loopback_host(self):
        server = dd.DshServer(["dsh"], 3080)
        argv = server.build_argv()
        self.assertEqual(argv[:2], ["dsh", "web"])
        self.assertIn("--host", argv)
        self.assertEqual(argv[argv.index("--host") + 1], "127.0.0.1")
        self.assertEqual(argv[argv.index("--port") + 1], "3080")
        self.assertIn("--no-open", argv)

    def test_safe_mode_uses_clean_web_profile(self):
        server = dd.DshServer(["dsh"], 0, safe_mode=True)
        argv = server.build_argv()
        self.assertIn("--profile", argv)
        self.assertIn(dd.SAFE_PROFILE, argv)
        self.assertIn("--from-default-profile", argv)
        self.assertEqual(argv[argv.index("--from-default-profile") + 1], "web")
        self.assertNotIn("web", argv[:3])
        self.assertEqual(argv[argv.index("--host") + 1], "127.0.0.1")


class DshEnvironmentTests(unittest.TestCase):
    def test_candidate_directory_precedes_system_node(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp) / "node-bin"
            bin_dir.mkdir()
            node = bin_dir / "node"
            node.write_text("#!/bin/sh\necho 0.3.0-rc.4\n", encoding="utf-8")
            node.chmod(0o755)
            dsh = bin_dir / "dsh"
            dsh.write_text("#!/usr/bin/env node\n", encoding="utf-8")
            dsh.chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}), mock.patch.object(
                dd, "_LOGIN_PATH_CACHE", (None, [])
            ):
                env = dd.dsh_environment([str(dsh)])
                self.assertEqual(env["PATH"].split(os.pathsep)[0], str(bin_dir))
                ok, detail = dd.probe_dsh([str(dsh)])
                self.assertTrue(ok, detail)
                self.assertIn("0.3.0-rc.4", detail)


class TrayPolicyTests(unittest.TestCase):
    def test_close_only_hides_when_enabled_available_and_not_quitting(self):
        self.assertTrue(dd.should_hide_to_tray(True, True, False))
        self.assertFalse(dd.should_hide_to_tray(False, True, False))
        self.assertFalse(dd.should_hide_to_tray(True, False, False))
        self.assertFalse(dd.should_hide_to_tray(True, True, True))

    def test_path_contains_directory(self):
        self.assertTrue(dd.path_contains_directory("/usr/bin:/home/u/.local/bin", Path("/home/u/.local/bin")))
        self.assertTrue(dd.path_contains_directory("/home/u/.local/bin/:/usr/bin", Path("/home/u/.local/bin")))
        self.assertFalse(dd.path_contains_directory("/usr/bin:/opt/bin", Path("/home/u/.local/bin")))
        self.assertFalse(dd.path_contains_directory("", Path("/home/u/.local/bin")))


class ClipboardPasteTests(unittest.TestCase):
    def test_clipboard_paste_script_embeds_image_and_escaped_text(self):
        image = b"\x89PNG\r\n\x1a\n-fake-png-"
        script = dd.clipboard_paste_script(image, 'line "one"\nдва')
        self.assertIn(base64.b64encode(image).decode("ascii"), script)
        self.assertIn(json.dumps("pasted-image.png"), script)
        self.assertIn(json.dumps('line "one"\nдва'), script)
        self.assertIn("new ClipboardEvent(\"paste\"", script)
        self.assertIn("transfer.items.add(new File", script)
        self.assertIn("target.dispatchEvent(event)", script)

    def test_clipboard_paste_script_custom_filename(self):
        script = dd.clipboard_paste_script(b"abc", filename='shot "1".png')
        self.assertIn(json.dumps('shot "1".png'), script)


class UpdateChannelTests(unittest.TestCase):
    class _Response:
        def __init__(self, payload):
            self.payload = payload

        def __enter__(self):
            return io.BytesIO(json.dumps(self.payload).encode("utf-8"))

        def __exit__(self, *_args):
            return False

    def test_nightly_falls_back_from_missing_nightly_tag_to_next(self):
        calls = []

        def fake_urlopen(request, timeout=8.0):
            calls.append(request.full_url)
            if request.full_url.endswith("/nightly"):
                raise HTTPError(request.full_url, 404, "Not Found", {}, None)
            if request.full_url.endswith("/next"):
                return self._Response({"version": "9.9.9-nightly"})
            raise AssertionError(request.full_url)

        with mock.patch.object(dd, "urlopen", side_effect=fake_urlopen):
            version, error = dd.fetch_latest_dsh_version(channel="nightly")
        self.assertEqual(version, "9.9.9-nightly")
        self.assertIsNone(error)
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0].endswith("/nightly"))
        self.assertTrue(calls[1].endswith("/next"))

    def test_stable_uses_latest_tag(self):
        calls = []

        def fake_urlopen(request, timeout=8.0):
            calls.append(request.full_url)
            return self._Response({"version": "0.3.0"})

        with mock.patch.object(dd, "urlopen", side_effect=fake_urlopen):
            version, error = dd.fetch_latest_dsh_version(channel="stable")
        self.assertEqual(version, "0.3.0")
        self.assertIsNone(error)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].endswith("/latest"))

    def test_unavailable_channel_reports_error(self):
        def fake_urlopen(request, timeout=8.0):
            raise HTTPError(request.full_url, 404, "Not Found", {}, None)

        with mock.patch.object(dd, "urlopen", side_effect=fake_urlopen):
            version, error = dd.fetch_latest_dsh_version(channel="nightly")
        self.assertIsNone(version)
        self.assertIn("nightly", error or "")


class ErrorClassificationTests(unittest.TestCase):
    def test_classification(self):
        self.assertEqual(dd.classify_update_error("check", "urlopen error timed out"), "network")
        self.assertEqual(dd.classify_update_error("install", "npm ERR! ENOSPC"), "space")
        self.assertEqual(dd.classify_update_error("install", "EACCES: permission denied"), "permission")
        self.assertEqual(dd.classify_update_error("install", "EBUSY"), "busy")
        self.assertEqual(dd.classify_update_error("install", "command not found: npm"), "missing-command")
        self.assertEqual(dd.classify_update_error("install", "version-mismatch"), "version-mismatch")
        self.assertEqual(dd.classify_update_error("install", "something odd"), "unknown")

    def test_summary_is_localized(self):
        old = dd.CURRENT_LOCALE
        try:
            dd.set_locale("ru")
            self.assertIn("сет", dd.update_error_summary("network").lower())
            dd.set_locale("en")
            self.assertIn("network", dd.update_error_summary("network").lower())
        finally:
            dd.CURRENT_LOCALE = old


class SettingsTests(unittest.TestCase):
    def test_v1_migration_and_extra_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_dir = Path(tmp)
            settings_file = config_dir / "settings.json"
            settings_file.write_text(
                json.dumps(
                    {
                        "dsh_command": ["/opt/dsh"],
                        "preferred_port": 4100,
                        "devtools": True,
                        "window": {"width": 990},
                        "unknown_future": {"keep": 1},
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.object(dd, "CONFIG_DIR", config_dir), mock.patch.object(
                dd, "SETTINGS_FILE", settings_file
            ):
                settings = dd.Settings.load()
                self.assertEqual(settings.version, 2)
                self.assertEqual(settings.dsh_command, ["/opt/dsh"])
                self.assertEqual(settings.preferred_port, 4100)
                self.assertTrue(settings.devtools)
                self.assertEqual(settings.locale, "auto")
                self.assertEqual(settings.updates["interval_seconds"], dd.UPDATE_DEFAULT_INTERVAL_SECONDS)
                self.assertEqual(settings.extra["unknown_future"], {"keep": 1})
                self.assertFalse(settings.close_to_tray)
                self.assertEqual(settings.runtime_mode, "auto")
                settings.close_to_tray = True
                settings.locale = "en"
                settings.runtime_mode = "bundled"
                settings.updates["channel"] = "nightly"
                settings.save()
                saved = json.loads(settings_file.read_text(encoding="utf-8"))
                self.assertEqual(saved["version"], 2)
                self.assertEqual(saved["unknown_future"], {"keep": 1})
                self.assertEqual(saved["locale"], "en")
                self.assertTrue(saved["close_to_tray"])
                self.assertEqual(saved["updates"]["channel"], "nightly")
                self.assertEqual(saved["runtime_mode"], "bundled")
                self.assertEqual(settings_file.stat().st_mode & 0o777, 0o600)
                again = dd.Settings.load()
                self.assertEqual(again.extra["unknown_future"], {"keep": 1})
                self.assertTrue(again.close_to_tray)
                self.assertEqual(again.locale, "en")
                self.assertEqual(again.updates["channel"], "nightly")
                self.assertEqual(again.runtime_mode, "bundled")

    def test_corrupt_file_uses_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_file = Path(tmp) / "settings.json"
            settings_file.write_text("{broken", encoding="utf-8")
            with mock.patch.object(dd, "SETTINGS_FILE", settings_file):
                settings = dd.Settings.load()
                self.assertEqual(settings.preferred_port, 3080)
                self.assertEqual(settings.version, 2)


class LocaleTests(unittest.TestCase):
    def test_detection_and_resolution(self):
        self.assertEqual(dd.detect_system_locale({"LANG": "ru_RU.UTF-8"}), "ru")
        self.assertEqual(dd.detect_system_locale({"LC_ALL": "en_US.UTF-8"}), "en")
        self.assertEqual(dd.detect_system_locale({}), "en")
        self.assertEqual(dd.resolve_locale("ru"), "ru")
        self.assertEqual(dd.resolve_locale("auto"), dd.detect_system_locale())
        self.assertEqual(dd.resolve_locale("garbage"), dd.detect_system_locale())

    def test_translations_have_all_keys(self):
        self.assertEqual(set(dd.STRINGS["ru"]), set(dd.STRINGS["en"]))


class CrashReportTests(unittest.TestCase):
    def test_payload_redaction_and_truncation(self):
        payload = dd.crash_report_payload(
            "bad-url",
            "http://127.0.0.1/?token=secret failed",
            command=["dsh", "web", "--url", "http://127.0.0.1/?token=secret"],
            exit_code=1,
            log_tail=("x" * (dd.CRASH_TAIL_BYTES + 100)),
            dsh_version="0.3.0-rc.4",
            now=datetime(2026, 12, 19, 16, 30, 0),
            session={"desktop": "GNOME", "sessionType": "wayland"},
        )
        self.assertNotIn("secret", json.dumps(payload, ensure_ascii=False))
        self.assertEqual(payload["schemaVersion"], 1)
        self.assertEqual(payload["kind"], "bad-url")
        self.assertEqual(payload["dshVersion"], "0.3.0-rc.4")
        self.assertEqual(payload["exitCode"], 1)
        self.assertLessEqual(len(payload["logTail"].encode("utf-8")), dd.CRASH_TAIL_BYTES)
        self.assertEqual(payload["session"]["desktop"], "GNOME")

    def test_write_report_and_prune(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "crash"
            path = dd.write_crash_report(
                "timeout",
                "server did not report an address",
                log_tail="line",
                directory=directory,
                now=datetime(2026, 12, 19, 16, 30, 0),
            )
            self.assertIsNotNone(path)
            assert path is not None
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["kind"], "timeout")
            self.assertEqual(data["logTail"], "line")
            for index in range(dd.CRASH_KEEP + 5):
                extra = directory / f"old-{index:02d}.json"
                extra.write_text("{}", encoding="utf-8")
                os.utime(extra, (index, index))
            dd.prune_crash_reports(directory, keep=5)
            remaining = sorted(item.name for item in directory.iterdir())
            self.assertLessEqual(len(remaining), 5)


class UpdateJournalTests(unittest.TestCase):
    def test_records_are_whitelisted_and_rotated(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal_path = Path(tmp) / "updates.jsonl"
            with mock.patch.object(dd, "UPDATE_JOURNAL_MAX_BYTES", 500):
                journal = dd.UpdateJournal(journal_path)
                journal.append(
                    "error",
                    phase="error",
                    operation="install",
                    currentVersion="1",
                    targetVersion="2",
                    errorCode="network",
                    secret="must-not-appear",
                )
                record = json.loads(journal_path.read_text(encoding="utf-8").splitlines()[0])
                self.assertEqual(record["event"], "error")
                self.assertEqual(record["errorCode"], "network")
                self.assertNotIn("secret", record)
                self.assertNotIn("message", record)
                for _ in range(10):
                    journal.append(
                        "done",
                        phase="done",
                        operation="install",
                        currentVersion="2",
                        targetVersion="2",
                    )
            self.assertTrue(journal_path.with_name("updates.jsonl.1").exists())
            current = journal_path.read_text(encoding="utf-8").splitlines()
            self.assertTrue(current)
            self.assertEqual(json.loads(current[-1])["event"], "done")


if __name__ == "__main__":
    unittest.main()
