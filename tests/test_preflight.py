"""Regression tests for preflight config loading and GUI wrapper scripts."""
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

SECURITY_STUB = """#!/bin/bash
if [[ "${1:-}" == "find-identity" ]]; then
  echo '  1) MOCK_IOS_FP_1111111111111111111111111111 "Apple Distribution: Example (TEAMID)"'
  echo '  2) MOCK_MAC_FP_2222222222222222222222222222 "Developer ID Application: Example (TEAMID)"'
  exit 0
fi
exit 0
"""

OSASCRIPT_STUB = """#!/usr/bin/env python3
import json
import os
import shlex
import subprocess
import sys

args = sys.argv[1:]
exprs = []
argv = []
i = 0
while i < len(args):
    if args[i] == "-e" and i + 1 < len(args):
        exprs.append(args[i + 1])
        i += 2
    elif args[i] == "--":
        argv = args[i + 1 :]
        break
    else:
        argv = args[i:]
        break

log_path = os.environ.get("OSASCRIPT_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"exprs": exprs, "argv": argv}) + "\\n")

script = "\\n".join(exprs)
if "on run argv" not in script or "quoted form of" not in script:
    print("Expected osascript to use 'on run argv' with 'quoted form of'", file=sys.stderr)
    sys.exit(99)

if len(argv) < 2:
    print("Expected at least releaseHome and scriptPath in argv", file=sys.stderr)
    sys.exit(98)

release_home = argv[0]
script_path = argv[1]
extra_args = argv[2:]

cmd = (
    "APPLE_RELEASE_HOME="
    + shlex.quote(release_home)
    + " /bin/bash "
    + shlex.quote(script_path)
)
for item in extra_args:
    cmd += " " + shlex.quote(item)

proc = subprocess.run(["/bin/sh", "-c", cmd], env=os.environ)
sys.exit(proc.returncode)
"""


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.repo = self._setup_repo(self.base / "apple-release")
        self.stub_bin = self.base / "stub-bin"
        self.stub_bin.mkdir()
        _write_executable(self.stub_bin / "security", SECURITY_STUB)
        _write_executable(self.stub_bin / "osascript", OSASCRIPT_STUB)
        self.osascript_log = self.base / "osascript.log"

    def _setup_repo(self, target: Path) -> Path:
        target.mkdir(parents=True, exist_ok=True)
        for name in ("lib", "bin", "config"):
            shutil.copytree(ROOT / name, target / name)
        (target / "config/shared.env").write_text(
            'export SIGNING_KEYCHAIN="/tmp/mock.keychain-db"\n'
            'export APPLE_DISTRIBUTION_FINGERPRINT="MOCK_IOS_FP_1111111111111111111111111111"\n'
            'export APPLE_DEVELOPER_ID_FINGERPRINT="MOCK_MAC_FP_2222222222222222222222222222"\n',
            encoding="utf-8",
        )
        return target

    def _env(self, repo: Path | None = None, **extra: str) -> dict[str, str]:
        env = dict(os.environ)
        env.pop("APPLE_RELEASE_PROJECT", None)
        env.pop("APPLE_RELEASE_LANE", None)
        env.pop("APPLE_RELEASE_SHARED_ENV", None)
        env.pop("APPLE_RELEASE_PROJECT_ENV", None)
        env.pop("APPLE_RELEASE_PROJECTS_DIR", None)
        env["PATH"] = f"{self.stub_bin}:{env.get('PATH', '')}"
        env["APPLE_RELEASE_HOME"] = str(repo or self.repo)
        env["OSASCRIPT_LOG"] = str(self.osascript_log)
        env.update(extra)
        return env

    def _write_project(self, repo: Path, name: str, lane: str) -> Path:
        path = repo / "config/projects" / f"{name}.env"
        path.write_text(
            f'export APPLE_RELEASE_PROJECT="{name}"\n'
            f'export APPLE_RELEASE_LANE="{lane}"\n'
            f'export APP_BUNDLE_ID="com.example.{name}"\n',
            encoding="utf-8",
        )
        return path

    def test_explicit_cli_project_overrides_stale_env_var(self):
        self._write_project(self.repo, "alpha", "ios-testflight")
        self._write_project(self.repo, "beta", "macos-developer-id")

        env = self._env(APPLE_RELEASE_PROJECT="alpha")
        result = subprocess.run(
            ["bash", str(self.repo / "bin/preflight-project.sh"), "beta"],
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Preflight OK: beta (macos-developer-id)", result.stdout)
        self.assertNotIn("alpha.env", result.stdout)

    def test_shared_env_overrides_projects_dir_before_computing_env_path(self):
        private_projects = self.base / "private-projects"
        private_projects.mkdir()
        (private_projects / "customapp.env").write_text(
            'export APPLE_RELEASE_PROJECT="customapp"\n'
            'export APPLE_RELEASE_LANE="ios-testflight"\n',
            encoding="utf-8",
        )
        (self.repo / "config/shared.env").write_text(
            f'export APPLE_RELEASE_PROJECTS_DIR={shlex.quote(str(private_projects))}\n'
            'export SIGNING_KEYCHAIN="/tmp/mock.keychain-db"\n'
            'export APPLE_DISTRIBUTION_FINGERPRINT="MOCK_IOS_FP_1111111111111111111111111111"\n',
            encoding="utf-8",
        )

        result = subprocess.run(
            ["bash", str(self.repo / "bin/preflight-project.sh"), "customapp"],
            env=self._env(),
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Preflight OK: customapp (ios-testflight)", result.stdout)

    def test_missing_project_config_fails_even_with_inherited_lane(self):
        env = self._env(
            APPLE_RELEASE_LANE="ios-testflight",
            APPLE_DISTRIBUTION_FINGERPRINT="MOCK_IOS_FP_1111111111111111111111111111",
        )
        result = subprocess.run(
            ["bash", str(self.repo / "bin/preflight-project.sh"), "missingproj"],
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Project env not found for 'missingproj'", result.stderr)
        self.assertNotIn("Preflight OK", result.stdout)

    def test_newly_bootstrapped_project_accepted_by_preflight_project_gui(self):
        env = self._env()
        boot = subprocess.run(
            [
                "bash",
                str(self.repo / "bin/bootstrap-project-config.sh"),
                "novaproject",
                "ios-testflight",
                "com.example.novaproject",
            ],
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(boot.returncode, 0, boot.stderr)

        result = subprocess.run(
            ["bash", str(self.repo / "bin/preflight-project-gui.sh"), "novaproject"],
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Preflight OK: novaproject (ios-testflight)", result.stdout)

        entries = [json.loads(line) for line in self.osascript_log.read_text().splitlines()]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["argv"][2], "novaproject")

    def test_gui_wrappers_reject_invalid_and_traversal_project_names(self):
        env = self._env()
        for script_name, args in (
            ("bin/preflight-project-gui.sh", ["../escape"]),
            ("bin/preflight-project-gui.sh", ["bad;touch /tmp/nope"]),
            ("bin/preflight-all-gui.sh", ["valid", "../escape"]),
        ):
            with self.subTest(script=script_name, args=args):
                result = subprocess.run(
                    ["bash", str(self.repo / script_name), *args],
                    env=env,
                    text=True,
                    capture_output=True,
                )
                self.assertEqual(result.returncode, 64)
                self.assertIn("Invalid Apple release project name", result.stderr)
                self.assertFalse(self.osascript_log.exists())

    def test_preflight_all_gui_forwards_arguments_and_discovers_projects(self):
        self._write_project(self.repo, "alpha", "ios-testflight")
        self._write_project(self.repo, "novaproject", "macos-developer-id")
        (self.repo / "config/projects/sample.example.env").write_text(
            'export APPLE_RELEASE_LANE="invalid"\n', encoding="utf-8"
        )
        env = self._env()

        # Single explicit argument forwarded through osascript
        single = subprocess.run(
            ["bash", str(self.repo / "bin/preflight-all-gui.sh"), "novaproject"],
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(single.returncode, 0, single.stderr)
        self.assertIn("Preflight OK: novaproject (macos-developer-id)", single.stdout)
        self.assertIn("All Apple release preflights OK: novaproject", single.stdout)
        self.assertNotIn("Preflight OK: alpha", single.stdout)

        # Multiple explicit arguments forwarded through osascript
        multi = subprocess.run(
            ["bash", str(self.repo / "bin/preflight-all-gui.sh"), "novaproject", "alpha"],
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(multi.returncode, 0, multi.stderr)
        self.assertIn("All Apple release preflights OK: novaproject alpha", multi.stdout)

        # No arguments: discovers configured project env files, ignoring templates/examples
        discovered = subprocess.run(
            ["bash", str(self.repo / "bin/preflight-all-gui.sh")],
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(discovered.returncode, 0, discovered.stderr)
        self.assertIn("Preflight OK: alpha (ios-testflight)", discovered.stdout)
        self.assertIn("Preflight OK: novaproject (macos-developer-id)", discovered.stdout)
        self.assertIn("All Apple release preflights OK: alpha novaproject", discovered.stdout)

    def test_apple_release_home_with_spaces_and_quotes_works_safely(self):
        spaced_repo = self._setup_repo(self.base / "My Apple Release 'Space'")
        self._write_project(spaced_repo, "novaproject", "ios-testflight")
        env = self._env(repo=spaced_repo)

        for script_name, args in (
            ("bin/preflight-project.sh", ["novaproject"]),
            ("bin/preflight-project-gui.sh", ["novaproject"]),
            ("bin/preflight-all.sh", ["novaproject"]),
            ("bin/preflight-all-gui.sh", ["novaproject"]),
            ("bin/preflight-all-gui.sh", []),
        ):
            with self.subTest(script=script_name, args=args):
                result = subprocess.run(
                    ["bash", str(spaced_repo / script_name), *args],
                    env=env,
                    text=True,
                    capture_output=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Preflight OK: novaproject (ios-testflight)", result.stdout)


if __name__ == "__main__":
    unittest.main()
