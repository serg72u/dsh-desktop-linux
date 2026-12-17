"""Unit tests for the DeepSeek Harness update helpers.

These tests cover only pure logic: semver comparison and how the update command
is chosen for each way of installing dsh. They need no display and no network.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import dsh_desktop as dd  # noqa: E402


class SemverTests(unittest.TestCase):
    def test_prerelease_ordering(self):
        self.assertTrue(dd.is_newer_version("0.3.0-rc.3", "0.2.2-rc.5"))
        self.assertTrue(dd.is_newer_version("0.2.2", "0.2.2-rc.5"))
        self.assertFalse(dd.is_newer_version("0.2.2-rc.5", "0.2.2"))
        self.assertTrue(dd.is_newer_version("0.3.0-rc.10", "0.3.0-rc.9"))
        self.assertTrue(dd.is_newer_version("0.3.0", "0.3.0-rc.3"))
        self.assertFalse(dd.is_newer_version("0.3.0", "0.3.0"))
        self.assertFalse(dd.is_newer_version("garbage", "0.3.0"))
        self.assertFalse(dd.is_newer_version("0.3.0", "garbage"))


class UpdateCommandTests(unittest.TestCase):
    def setUp(self):
        self._find_tool = dd.find_tool
        self._npm_global_root = dd.npm_global_root

    def tearDown(self):
        dd.find_tool = self._find_tool
        dd.npm_global_root = self._npm_global_root

    def test_npx_cache_uses_npx(self):
        dd.find_tool = lambda name: "/usr/bin/npx"
        argv, note = dd.build_update_command(
            ["/home/u/.npm/_npx/abc/node_modules/.bin/dsh"], "0.4.0"
        )
        self.assertEqual(argv, ["/usr/bin/npx", "-y", "@deepseek-ai/dsh@0.4.0", "--version"])
        self.assertEqual(note, "")

    def test_global_npm_install(self):
        dd.find_tool = lambda name: "/usr/bin/npm"
        dd.npm_global_root = lambda npm: Path("/fake/lib/node_modules")
        argv, note = dd.build_update_command(
            ["/fake/lib/node_modules/@deepseek-ai/dsh/lib/bin.js"], "0.4.0"
        )
        self.assertEqual(argv, ["/usr/bin/npm", "install", "-g", "@deepseek-ai/dsh@0.4.0"])
        self.assertEqual(note, "")

    def test_local_install_is_not_modified(self):
        dd.find_tool = lambda name: "/usr/bin/npm"
        dd.npm_global_root = lambda npm: Path("/fake/lib/node_modules")
        argv, note = dd.build_update_command(
            ["/home/u/proj/node_modules/@deepseek-ai/dsh/lib/bin.js"], "0.4.0"
        )
        self.assertIsNone(argv)
        self.assertIn("вручную", note)

    def test_missing_dsh(self):
        argv, note = dd.build_update_command(None, "0.4.0")
        self.assertIsNone(argv)
        self.assertTrue(note)


if __name__ == "__main__":
    unittest.main()
