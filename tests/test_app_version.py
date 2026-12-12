"""The version a build reports is the version it was built for.

gen_version_info.py runs in every build workflow and in make.cmd. It writes the Windows version
resource and src/_version.py; updater.py reads the latter and falls back to APP_VERSION when run
from source. These tests run the generator and the app in a scratch copy of src/, so the checked-in
tree is never written to.

Run from the repository root: python -m unittest discover -s tests
"""

import ast
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "src")
FILES = ("gen_version_info.py", "version_info_template.txt", "updater.py")


def source_app_version():
    with open(os.path.join(SRC, "updater.py"), "r", encoding="utf-8") as f:
        return re.search(r'^APP_VERSION = "([^"]+)"', f.read(), re.MULTILINE).group(1)


class AppVersionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        for name in FILES:
            shutil.copy2(os.path.join(SRC, name), self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_py(self, args, version=None):
        env = dict(os.environ)
        env.pop("UPDATER_VERSION", None)
        env.pop("GIT_VER", None)
        env.pop("PYTHONDONTWRITEBYTECODE", None)  # the app's own module cache is part of the test
        if version is not None:
            env["UPDATER_VERSION"] = version
        result = subprocess.run(
            [sys.executable, *args], cwd=self.tmp, env=env,
            capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def reported_version(self):
        return self.run_py(["updater.py", "--version"]).strip()

    def test_build_reports_the_version_it_was_built_for(self):
        # What the workflows pass: a release tag, a release candidate, a PR build, a push build
        # and a snapshot name, which is free text. "commit-07845f2" and "test build 'x'" have the
        # same length and follow within a second, which a stale module cache would not notice.
        for version in ("1.0.2", "1.0.3-RC1", "PR-29", "commit-07845f2", "test build 'x'"):
            with self.subTest(version=version):
                self.run_py(["gen_version_info.py"], version)
                self.assertEqual(self.reported_version(), version)

    def test_regenerating_never_reports_the_previous_build(self):
        # Equal length and the same mtime: the module cache cannot tell the two files apart.
        module = os.path.join(self.tmp, "_version.py")
        self.run_py(["gen_version_info.py"], "PR-0029")
        self.assertEqual(self.reported_version(), "PR-0029")
        stamp = os.stat(module).st_mtime_ns
        self.run_py(["gen_version_info.py"], "PR-0030")
        os.utime(module, ns=(stamp, stamp))
        self.assertEqual(self.reported_version(), "PR-0030")

    def test_regenerating_clears_every_optimization_level(self):
        module = os.path.join(self.tmp, "_version.py")
        self.run_py(["gen_version_info.py"], "PR-0029")
        for flags in ([], ["-O"], ["-OO"]):
            self.assertEqual(self.run_py([*flags, "updater.py", "--version"]).strip(), "PR-0029")
        stamp = os.stat(module).st_mtime_ns
        self.run_py(["gen_version_info.py"], "PR-0030")
        os.utime(module, ns=(stamp, stamp))
        for flags in ([], ["-O"], ["-OO"]):
            with self.subTest(flags=flags):
                self.assertEqual(self.run_py([*flags, "updater.py", "--version"]).strip(), "PR-0030")

    def test_windows_resource_keeps_the_numeric_version(self):
        self.run_py(["gen_version_info.py"], "1.0.2")
        with open(os.path.join(self.tmp, "version_info.txt"), "r", encoding="utf-8") as f:
            resource = f.read()
        self.assertIn("filevers=(1, 0, 2, 0)", resource)
        self.assertIn("StringStruct('FileVersion', '1.0.2.0')", resource)
        self.assertIn("StringStruct('ProductVersion', '1.0.2')", resource)

    def test_windows_product_version_names_the_build(self):
        # The numeric fields cannot tell these apart; the product version string can.
        for version in ("PR-21", "commit-abc1234", "1.0.3-RC1", "test build 'x' \\ y"):
            with self.subTest(version=version):
                self.run_py(["gen_version_info.py"], version)
                with open(os.path.join(self.tmp, "version_info.txt"), "r", encoding="utf-8") as f:
                    resource = f.read()
                # PyInstaller reads the file as a Python expression.
                start = resource.index("VSVersionInfo(")
                tree = ast.parse(resource[start:], mode="eval")
                strings = {
                    node.args[0].value: node.args[1].value
                    for node in ast.walk(tree)
                    if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "StringStruct"
                }
                self.assertEqual(strings["ProductVersion"], version)

    def test_source_run_reports_app_version(self):
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "_version.py")))
        self.assertEqual(self.reported_version(), source_app_version())

    def test_build_without_a_version_uses_app_version(self):
        self.run_py(["gen_version_info.py"])
        self.assertEqual(self.reported_version(), source_app_version())

    def test_generated_module_is_not_committed(self):
        with open(os.path.join(HERE, "..", ".gitignore"), "r", encoding="utf-8") as f:
            self.assertIn("src/_version.py", f.read().split())
        try:
            tracked = subprocess.run(
                ["git", "ls-files", "--", "src/_version.py"], cwd=os.path.join(HERE, ".."),
                capture_output=True, text=True, timeout=30,
            )
        except OSError:
            self.skipTest("git is not available")
        if tracked.returncode != 0:
            self.skipTest("not a git checkout")
        self.assertEqual(tracked.stdout.strip(), "")


class WindowTitleTests(unittest.TestCase):
    def test_title_and_log_show_the_version(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("updater_title", os.path.join(SRC, "updater.py"))
        updater = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(updater)
        App = updater.RFSuiteUpdaterApp
        root = mock.Mock()
        with mock.patch.object(updater, "APP_VERSION", "PR-29"), \
                mock.patch.object(updater.tk, "StringVar"), mock.patch.object(updater.tk, "BooleanVar"), \
                mock.patch.object(App, "_set_icon"), mock.patch.object(App, "_configure_styles"), \
                mock.patch.object(App, "_build_ui"), mock.patch.object(App, "log") as log:
            App(root)
        root.title.assert_called_once_with(f"{updater.APP_TITLE} PR-29")
        log.assert_any_call(f"{updater.APP_TITLE} PR-29")


if __name__ == "__main__":
    unittest.main()
