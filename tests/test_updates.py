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
        # find_tool already resolved the executable; do not require the path to
        # exist locally (CI runners have node/npx outside /usr/bin).
        dd.find_tool = lambda name: "/ci/tools/npx"
        argv, note = dd.build_update_command(
            ["/home/u/.npm/_npx/abc/node_modules/.bin/dsh"], "0.4.0"
        )
        self.assertEqual(argv, ["/ci/tools/npx", "-y", "@deepseek-ai/dsh@0.4.0", "--version"])
        self.assertEqual(note, "")

    def test_global_npm_install(self):
        dd.find_tool = lambda name: "/ci/tools/npm"
        dd.npm_global_root = lambda npm: Path("/fake/lib/node_modules")
        argv, note = dd.build_update_command(
            ["/fake/lib/node_modules/@deepseek-ai/dsh/lib/bin.js"], "0.4.0"
        )
        self.assertEqual(argv, ["/ci/tools/npm", "install", "-g", "@deepseek-ai/dsh@0.4.0"])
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

    def test_nvm_prefix_uses_matching_npm_when_gui_path_lacks_nvm(self):
        import os
        import stat
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp) / "node-v24.24.0"
            dsh_package = prefix / "lib" / "node_modules" / "@deepseek-ai" / "dsh"
            (dsh_package / "lib").mkdir(parents=True)
            (dsh_package / "lib" / "bin.js").write_text("// entry\n", encoding="utf-8")
            (prefix / "bin").mkdir()
            dsh_link = prefix / "bin" / "dsh"
            dsh_link.symlink_to(dsh_package / "lib" / "bin.js")
            fake_npm = prefix / "bin" / "npm"
            fake_npm.write_text(
                "#!/bin/sh\n"
                "case \":$PATH:\" in *\":" + str(prefix / "bin") + ":\"*) ;; *) exit 7 ;; esac\n"
                "if [ \"$1\" = root ] && [ \"$2\" = -g ]; then echo \"" + str(prefix / "lib" / "node_modules") + "\"; exit 0; fi\n"
                "exit 1\n",
                encoding="utf-8",
            )
            fake_npm.chmod(fake_npm.stat().st_mode | stat.S_IXUSR)
            dd.find_tool = lambda name: "/usr/bin/npm"
            argv, note = dd.build_update_command([str(dsh_link)], "0.3.0-rc.5")
            self.assertEqual(
                argv,
                [str(fake_npm), "install", "-g", "@deepseek-ai/dsh@0.3.0-rc.5"],
            )
            self.assertEqual(note, "")
            self.assertEqual(dd.node_prefix_for_path(str(dsh_link)), prefix)

    def test_update_worker_receives_node_environment(self):
        # The worker must run npm/bun/volta with the selected dsh's Node in PATH.
        command = ["/home/u/.nvm/versions/node/v24.24.0/bin/dsh"]
        env = dd.dsh_environment(command)
        self.assertEqual(
            env["PATH"].split(":")[0],
            "/home/u/.nvm/versions/node/v24.24.0/bin",
        )


if __name__ == "__main__":
    unittest.main()
